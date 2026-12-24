from .base import Channel, ChannelError, ManualChannel

CHANNELS: dict = {ManualChannel.name: ManualChannel()}


def get_channel(name: str) -> Channel:
    try:
        return CHANNELS[name]
    except KeyError:
        raise ChannelError(f"알 수 없는 발송 채널입니다: {name}") from None
