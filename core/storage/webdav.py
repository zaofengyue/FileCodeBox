import hashlib
import os
import tempfile
import xml.etree.ElementTree as ET
from pathlib import PurePosixPath
from typing import BinaryIO, Optional
from urllib.parse import quote, unquote, urljoin, urlsplit

import aiofiles
import aiohttp
import asyncio
from starlette.background import BackgroundTask

from core.errors import StorageError
from core.logger import logger
from core.settings import settings
from core.utils import get_file_url, sanitize_filename

from core.storage._base import (
    FileStorageInterface,
    StoredDownload,
    StoredFile,
    build_attachment_headers,
)

_DAV_NS = "{DAV:}"


class WebDAVFileStorage(FileStorageInterface):
    def __init__(self):
        if not hasattr(self, "_initialized"):
            self.base_url = settings.webdav_url.rstrip("/") + "/"
            self.root_path = (
                str(getattr(settings, "webdav_root_path", "") or "")
                .replace("\\", "/")
                .strip("/")
            )
            # aiohttp 4.0 移除 BasicAuth(auth=...) 参数——改用编码后的 Authorization 头
            self.auth_headers = {
                "Authorization": aiohttp.encode_basic_auth(
                    settings.webdav_username, settings.webdav_password
                )
            }
            self._initialized = True

    def _normalize_rel_path(self, path: str) -> str:
        raw = str(path or "").replace("\\", "/").strip("/")
        parts = [p for p in raw.split("/") if p and p != "."]
        if any(p == ".." for p in parts):
            raise ValueError("非法文件路径")
        return "/".join(parts)

    def _build_url(self, path: str) -> str:
        rel_path = self._normalize_rel_path(path)
        if self.root_path:
            full_path = f"{self.root_path}/{rel_path}" if rel_path else self.root_path
        else:
            full_path = rel_path
        encoded_path = quote(full_path, safe="/")
        return f"{self.base_url}{encoded_path}"

    def _resolve_href_url(self, href: str) -> str:
        """Resolve a WebDAV <href> strictly within self.base_url's origin."""
        raw_href = href.strip()
        parsed = urlsplit(raw_href)
        base_parsed = urlsplit(self.base_url)
        if parsed.scheme or parsed.netloc:
            if (
                parsed.scheme.lower() != base_parsed.scheme.lower()
                or parsed.netloc.lower() != base_parsed.netloc.lower()
            ):
                raise StorageError(
                    status_code=502,
                    detail="WebDAV 返回了非同源路径，已拒绝发送请求",
                )
            return f"{base_parsed.scheme}://{base_parsed.netloc}{parsed.path}"
        if parsed.path.startswith("/"):
            return f"{base_parsed.scheme}://{base_parsed.netloc}{parsed.path}"
        resolved = urljoin(self.base_url, raw_href)
        resolved_parsed = urlsplit(resolved)
        if (
            resolved_parsed.scheme.lower() != base_parsed.scheme.lower()
            or resolved_parsed.netloc.lower() != base_parsed.netloc.lower()
        ):
            raise StorageError(
                status_code=502,
                detail="WebDAV 返回了非同源路径，已拒绝发送请求",
            )
        return resolved

    def _protected_dirs(self) -> set[str]:
        protected = {"", ".", "share", "share/data"}
        storage_prefix = self._normalize_rel_path(
            getattr(settings, "storage_path", "") or ""
        )
        if storage_prefix:
            protected.add(storage_prefix)
            protected.add(f"{storage_prefix}/share")
            protected.add(f"{storage_prefix}/share/data")
        return protected

    async def _mkdir_p(self, directory_path: str):
        """递归创建目录（类似 mkdir -p），自动包含 webdav_root_path。"""
        rel_dir = self._normalize_rel_path(unquote(directory_path))
        full_dir = (
            f"{self.root_path}/{rel_dir}"
            if self.root_path and rel_dir
            else (self.root_path or rel_dir)
        )
        if not full_dir:
            return

        base_parsed = urlsplit(self.base_url)
        base_origin = f"{base_parsed.scheme}://{base_parsed.netloc}"
        base_path = base_parsed.path.rstrip("/")

        current_parts: list[str] = []
        async with aiohttp.ClientSession(headers=self.auth_headers) as session:
            for part in full_dir.split("/"):
                if not part:
                    continue
                current_parts.append(part)
                encoded = quote("/".join(current_parts), safe="/")
                url = f"{base_origin}{base_path}/{encoded}"
                async with session.head(url) as resp:
                    if resp.status == 404:
                        async with session.request("MKCOL", url) as mkcol_resp:
                            if mkcol_resp.status not in (200, 201, 405, 409):
                                content = await mkcol_resp.text()
                                raise StorageError(
                                    status_code=mkcol_resp.status,
                                    detail=f"目录创建失败: {content[:200]}",
                                )

    def _parse_dav_responses(self, xml_content: str) -> Optional[list[ET.Element]]:
        """Parse WebDAV Multi-Status XML regardless of namespace prefix."""
        try:
            root = ET.fromstring(xml_content)
        except ET.ParseError as exc:
            logger.warning(f"解析 WebDAV XML 响应失败: {exc}")
            return None
        return root.findall(f".//{_DAV_NS}response")

    async def _is_dir_empty(
        self, dir_path: str, session: Optional[aiohttp.ClientSession] = None
    ) -> bool:
        """检查目录是否为空（解析失败或结果异常时默认返回 False，防止误删）。"""
        url = self._build_url(dir_path)

        async def _check(sess: aiohttp.ClientSession) -> bool:
            async with sess.request("PROPFIND", url, headers={"Depth": "1"}) as resp:
                if resp.status != 207:
                    return False
                content = await resp.text()
                responses = self._parse_dav_responses(content)
                if responses is None:
                    return False
                # Exactly 1 response means only the collection itself exists.
                return len(responses) == 1

        if session is not None:
            return await _check(session)
        async with aiohttp.ClientSession(headers=self.auth_headers) as own_session:
            return await _check(own_session)

    async def _delete_empty_dirs(self, file_path: str, session: aiohttp.ClientSession):
        """递归删除空目录，遇到受保护根目录立即停止。"""
        protected = self._protected_dirs()
        norm_path = self._normalize_rel_path(file_path)
        current = PurePosixPath(norm_path).parent

        while True:
            current_str = current.as_posix()
            if current_str in protected:
                break
            if not await self._is_dir_empty(current_str, session=session):
                break

            url = self._build_url(current_str)
            async with session.delete(url) as resp:
                if resp.status not in (200, 204, 404):
                    break

            parent = current.parent
            if parent == current:
                break
            current = parent

    async def save_file(
        self, stream: BinaryIO, save_path: str, content_type: Optional[str] = None
    ):
        """保存文件（自动创建目录，流式上传）"""
        path_obj = PurePosixPath(self._normalize_rel_path(save_path))
        directory_path = path_obj.parent.as_posix()
        if directory_path == ".":
            directory_path = ""
        filename = await sanitize_filename(path_obj.name)
        safe_save_path = (
            f"{directory_path}/{filename}" if directory_path else filename
        )

        try:
            await self._mkdir_p(directory_path)
            url = self._build_url(safe_save_path)

            async def file_sender():
                chunk_size = 256 * 1024
                while True:
                    chunk = await asyncio.to_thread(stream.read, chunk_size)
                    if not chunk:
                        break
                    yield chunk

            async with aiohttp.ClientSession(headers=self.auth_headers) as session:
                async with session.put(
                    url,
                    data=file_sender(),
                    headers={"Content-Type": content_type or "application/octet-stream"},
                ) as resp:
                    if resp.status not in (200, 201, 204):
                        content = await resp.text()
                        raise StorageError(
                            status_code=resp.status,
                            detail=f"文件上传失败: {content[:200]}",
                        )
        except aiohttp.ClientError as e:
            raise StorageError(status_code=503, detail=f"WebDAV连接异常: {str(e)}")

    async def delete_file(self, file_code: StoredFile):
        """删除 WebDAV 文件及空目录"""
        file_path = file_code.get_file_path()
        url = self._build_url(file_path)
        try:
            async with aiohttp.ClientSession(headers=self.auth_headers) as session:
                async with session.delete(url) as resp:
                    if resp.status not in (200, 204, 404):
                        content = await resp.text()
                        raise StorageError(
                            status_code=resp.status,
                            detail=f"WebDAV删除失败: {content[:200]}",
                        )
                await self._delete_empty_dirs(file_path, session)
        except aiohttp.ClientError as e:
            raise StorageError(status_code=503, detail=f"WebDAV连接异常: {str(e)}")

    async def get_file_url(self, file_code: StoredFile):
        return await get_file_url(file_code.code)

    async def get_file_response(self, file_code: StoredFile):
        """获取文件响应（代理模式）"""
        try:
            filename = file_code.prefix + file_code.suffix
            url = self._build_url(file_code.get_file_path())
            content_length = None

            session = aiohttp.ClientSession(headers=self.auth_headers)
            try:
                try:
                    async with session.head(url) as resp:
                        if resp.status == 404:
                            raise StorageError(
                                status_code=404, detail="文件已过期删除"
                            )
                        if resp.status == 200 and "Content-Length" in resp.headers:
                            content_length = int(resp.headers["Content-Length"])
                except StorageError:
                    raise
                except aiohttp.ClientError as e:
                    raise StorageError(
                        status_code=503, detail=f"WebDAV连接异常: {str(e)}"
                    ) from e
                except Exception:
                    pass
            except BaseException:
                await session.close()
                raise

            async def stream_generator():
                try:
                    async with session.get(url) as resp:
                        if resp.status != 200:
                            raise StorageError(
                                status_code=resp.status,
                                detail=f"文件获取失败{resp.status}: {await resp.text()}",
                            )
                        chunk_size = 65536
                        while True:
                            chunk = await resp.content.read(chunk_size)
                            if not chunk:
                                break
                            yield chunk
                finally:
                    await session.close()

            headers = build_attachment_headers(filename, content_length)
            return StoredDownload(
                filename=filename,
                headers=headers,
                stream_factory=stream_generator,
                background=BackgroundTask(session.close),
            )
        except aiohttp.ClientError as e:
            raise StorageError(status_code=503, detail=f"WebDAV连接异常: {str(e)}")

    async def save_chunk(
        self,
        upload_id: str,
        chunk_index: int,
        chunk_data: bytes,
        chunk_hash: str,
        save_path: str,
    ):
        """保存分片到 WebDAV"""
        norm_save = self._normalize_rel_path(save_path)
        chunk_dir = (PurePosixPath(norm_save).parent / "chunks" / upload_id).as_posix()
        chunk_path = f"{chunk_dir}/{chunk_index}.part"

        await self._mkdir_p(chunk_dir)

        chunk_url = self._build_url(chunk_path)
        async with aiohttp.ClientSession(headers=self.auth_headers) as session:
            async with session.put(chunk_url, data=chunk_data) as resp:
                if resp.status not in (200, 201, 204):
                    content = await resp.text()
                    raise StorageError(
                        status_code=resp.status,
                        detail=f"分片上传失败: {content[:200]}",
                    )

    async def merge_chunks(
        self,
        upload_id: str,
        total_chunks: int,
        chunk_size: int,
        save_path: str,
        chunk_records: dict,
    ) -> tuple[str, str]:
        """合并 WebDAV 上的分片文件，使用临时文件避免内存问题。"""
        file_sha256 = hashlib.sha256()
        norm_save = self._normalize_rel_path(save_path)
        chunk_dir = (PurePosixPath(norm_save).parent / "chunks" / upload_id).as_posix()

        with tempfile.NamedTemporaryFile(delete=False) as temp_file:
            temp_path = temp_file.name

        try:
            async with aiohttp.ClientSession(headers=self.auth_headers) as session:
                async with aiofiles.open(temp_path, "wb") as out_file:
                    for i in range(total_chunks):
                        chunk_path = f"{chunk_dir}/{i}.part"
                        chunk_url = self._build_url(chunk_path)
                        chunk_record = self._get_chunk_record(chunk_records, i)

                        async with session.get(chunk_url) as resp:
                            if resp.status != 200:
                                raise ValueError(f"分片{i}文件不存在或无法访问")
                            chunk_data = await resp.read()

                        self._verify_and_hash_chunk(
                            i, chunk_record, chunk_data, file_sha256
                        )
                        await out_file.write(chunk_data)
                        del chunk_data

                output_dir = PurePosixPath(norm_save).parent.as_posix()
                if output_dir == ".":
                    output_dir = ""
                await self._mkdir_p(output_dir)

                output_url = self._build_url(norm_save)

                async def file_sender():
                    async with aiofiles.open(temp_path, "rb") as f:
                        while True:
                            chunk = await f.read(256 * 1024)
                            if not chunk:
                                break
                            yield chunk

                async with session.put(output_url, data=file_sender()) as resp:
                    if resp.status not in (200, 201, 204):
                        content = await resp.text()
                        raise StorageError(
                            status_code=resp.status,
                            detail=f"合并文件上传失败: {content[:200]}",
                        )
        finally:
            if os.path.exists(temp_path):
                os.unlink(temp_path)

        return save_path, file_sha256.hexdigest()

    async def clean_chunks(self, upload_id: str, save_path: str):
        """清理 WebDAV 上的临时分片文件与空 chunks 目录（失败向上抛出供上层重试）。"""
        norm_save = self._normalize_rel_path(save_path)
        chunks_parent = (PurePosixPath(norm_save).parent / "chunks").as_posix()
        chunk_dir = f"{chunks_parent}/{upload_id}"
        chunk_dir_url = self._build_url(chunk_dir)
        try:
            async with aiohttp.ClientSession(headers=self.auth_headers) as session:
                async with session.request(
                    "PROPFIND", chunk_dir_url, headers={"Depth": "1"}
                ) as resp:
                    if resp.status == 404:
                        logger.info(f"分片目录不存在: {chunk_dir_url}")
                    elif resp.status == 207:
                        xml_data = await resp.text()
                        responses = self._parse_dav_responses(xml_data)
                        if responses is None:
                            raise StorageError(
                                status_code=502,
                                detail="解析 WebDAV 分片列表响应失败",
                            )
                        for item in responses:
                            href_el = item.find(f"{_DAV_NS}href")
                            if href_el is None or not href_el.text:
                                continue
                            href_text = href_el.text.strip()
                            if not unquote(urlsplit(href_text).path).endswith(".part"):
                                continue
                            file_url = self._resolve_href_url(href_text)
                            async with session.delete(file_url) as delete_resp:
                                if delete_resp.status not in (200, 204, 404):
                                    raise StorageError(
                                        status_code=delete_resp.status,
                                        detail=f"删除分片文件失败: {href_text}",
                                    )

                        async with session.delete(chunk_dir_url) as delete_resp:
                            if delete_resp.status not in (200, 204, 404):
                                raise StorageError(
                                    status_code=delete_resp.status,
                                    detail=f"删除分片目录失败: {chunk_dir_url}",
                                )
                    else:
                        content = await resp.text()
                        raise StorageError(
                            status_code=resp.status,
                            detail=f"查询分片目录失败: {content[:200]}",
                        )

                # 尽力清理已变空的 chunks/ 父目录，避免阻断后续过期时的上层空目录回收
                if chunks_parent not in self._protected_dirs():
                    try:
                        if await self._is_dir_empty(chunks_parent, session=session):
                            async with session.delete(self._build_url(chunks_parent)):
                                pass
                    except Exception:
                        pass
        except aiohttp.ClientError as e:
            raise StorageError(
                status_code=503, detail=f"WebDAV连接异常: {str(e)}"
            ) from e

    async def file_exists(self, save_path: str) -> bool:
        """检查文件是否存在于 WebDAV"""
        url = self._build_url(save_path)
        async with aiohttp.ClientSession(headers=self.auth_headers) as session:
            async with session.head(url) as resp:
                return resp.status == 200
