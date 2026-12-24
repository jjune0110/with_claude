"""알림 발송 채널. 새 채널(문자, 카카오 알림톡 등)은 Channel 을 상속해 send() 만 구현하고 CHANNELS 에 등록한다.

- send(notification): 발송에 성공하면 정상 반환, 실패하면 ChannelError 를 일으킨다.
- notification 은 dict: id, type, subject, body, recipients([{name, relation, phone}]), family_id ...
- 현재는 '수동' 채널만 제공한다. 수동 채널은 문구를 복사해 직접 전송한 뒤 화면에서 '발송 완료'로 처리한다.
"""
from __future__ import annotations


class ChannelError(Exception):
    """발송 실패. 메시지는 이력의 실패 사유로 기록된다."""


class Channel:
    name = ""
    auto_send = False  # True 이면 NotificationService.dispatch() 로 프로그램이 직접 발송한다

    def send(self, notification: dict) -> None:
        raise NotImplementedError


class ManualChannel(Channel):
    name = "수동"
    auto_send = False

    def send(self, notification: dict) -> None:
        raise ChannelError("수동 채널은 직접 발송한 뒤 '발송 완료'로 처리합니다.")
