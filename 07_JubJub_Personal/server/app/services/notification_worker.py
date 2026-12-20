"""서버 실행 중 커밋된 푸시 대기열을 주기적으로 발송해요."""

import asyncio
import logging

from app.services.notification_push import dispatch_pending_pushes

logger = logging.getLogger(__name__)


async def push_loop():
    while True:
        try:
            await asyncio.to_thread(dispatch_pending_pushes, limit=50)
        except Exception:
            logger.warning("푸시 발송 주기를 완료하지 못했어요. 다음 주기에 재시도합니다.")
        await asyncio.sleep(5)
