# @Time    : 2023/8/15 22:00
# @Author  : Lan
# @File    : tasks.py
# @Software: PyCharm
import asyncio
import datetime
import os

from tortoise.expressions import Q

from apps.base.models import (
    FileCodes,
    KeyValue,
    PresignUploadSession,
    StorageReservation,
    UploadChunk,
)
from apps.base.utils import ip_limit, get_chunk_file_path_name
from apps.base.config import refresh_settings
from core.logger import logger
from core.settings import settings, data_root
from core.storage import FileStorageInterface, StoredFile, storages
from apps.base.services import stored_file_of
from apps.base.local_share import should_skip_storage_delete
from core.utils import get_now


def _cleanup_local_empty_dirs() -> None:
    """Delete empty directories under local share/data bottom-up, keeping the root."""
    storage_prefix = str(getattr(settings, "storage_path", "") or "").replace("\\", "/").strip("/")
    base_dir = os.path.join(data_root, *storage_prefix.split("/"), "share", "data") if storage_prefix else os.path.join(data_root, "share", "data")
    if not os.path.isdir(base_dir):
        return
    base_dir_abs = os.path.abspath(base_dir)
    for root, _dirs, _files in os.walk(base_dir_abs, topdown=False):
        if os.path.abspath(root) == base_dir_abs:
            continue
        try:
            if not os.listdir(root):
                os.rmdir(root)
        except OSError:
            pass


async def delete_expire_files():
    while True:
        try:
            await refresh_settings()
            file_storage: FileStorageInterface = storages[settings.file_storage]()
            await ip_limit["error"].remove_expired_ip()
            await ip_limit["metadata"].remove_expired_ip()
            await ip_limit["upload"].remove_expired_ip()
            await ip_limit["login"].remove_expired_ip()
            now = await get_now()
            await StorageReservation.filter(expires_at__lte=now).delete()
            # 方案 B：过期时间已过 OR 剩余次数归零，先到先删
            expire_data = await FileCodes.filter(
                Q(expired_at__lt=now) | Q(expired_count=0)
            ).all()
            for exp in expire_data:
                try:
                    if not should_skip_storage_delete(exp):
                        await file_storage.delete_file(stored_file_of(exp))
                except Exception as e:
                    logger.error(f"删除过期文件失败 code={exp.code}: {e}")
                try:
                    await KeyValue.filter(key=f"admin_file_metadata:{exp.id}").delete()
                    await exp.delete()
                except Exception as e:
                    logger.error(f"删除记录失败 code={exp.code}: {e}")
            # 删除过期文件后再自底向上清理本地空目录
            if settings.file_storage == "local":
                await asyncio.to_thread(_cleanup_local_empty_dirs)
        except Exception as e:
            logger.error(e)
        finally:
            await asyncio.sleep(600)


async def clean_incomplete_uploads():
    while True:
        try:
            await refresh_settings()
            file_storage: FileStorageInterface = storages[settings.file_storage]()
            expire_hours = getattr(settings, "chunk_expire_hours", 24)
            now = await get_now()
            expire_time = now - datetime.timedelta(hours=expire_hours)
            expired_sessions = await UploadChunk.filter(
                chunk_index=-1, created_at__lt=expire_time
            ).all()

            for session in expired_sessions:
                try:
                    save_path = session.save_path
                    if not save_path:
                        _, _, _, _, save_path = await get_chunk_file_path_name(
                            session.file_name, session.upload_id
                        )
                    await file_storage.clean_chunks(session.upload_id, save_path)
                except Exception as e:
                    logger.error(
                        f"清理分片文件失败 upload_id={session.upload_id}: {e}"
                    )
                    # 存储清理失败（包括部分删除）时保留记录，下轮继续重试。
                    continue

                try:
                    await UploadChunk.filter(upload_id=session.upload_id).delete()
                    await StorageReservation.filter(
                        token=f"chunk:{session.upload_id}"
                    ).delete()
                    logger.info(f"已清理过期上传会话 upload_id={session.upload_id}")
                except Exception as e:
                    logger.error(
                        f"删除分片记录失败 upload_id={session.upload_id}: {e}"
                    )

        except Exception as e:
            logger.error(f"清理未完成上传任务异常: {e}")
        finally:
            await asyncio.sleep(3600)


async def clean_expired_presign_sessions():
    while True:
        try:
            await refresh_settings()
            storage: FileStorageInterface = storages[settings.file_storage]()
            now = await get_now()
            expired_sessions = await PresignUploadSession.filter(
                expires_at__lt=now
            ).all()
            for session in expired_sessions:
                if session.mode == "direct":
                    try:
                        if await storage.file_exists(session.save_path):
                            await storage.delete_file(
                                StoredFile(
                                    file_path=os.path.dirname(session.save_path),
                                    uuid_file_name=os.path.basename(session.save_path),
                                )
                            )
                    except Exception as e:
                        logger.error(
                            "清理过期直传文件失败 "
                            f"upload_id={session.upload_id}: {e}"
                        )
                await StorageReservation.filter(
                    token=f"presign:{session.upload_id}"
                ).delete()
                await session.delete()
        except Exception as e:
            logger.error(f"清理过期预签名会话异常: {e}")
        finally:
            await asyncio.sleep(900)
