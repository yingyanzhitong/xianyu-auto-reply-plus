"""聊天通知分类，复用自动回复识别的交易及平台系统文案。"""

# 需要跳过自动回复的系统消息列表（参照旧框架message_handler_core.py）
# 这些消息不需要自动回复
# 注意：评价消息需要单独处理自动评价，不在此处跳过
SYSTEM_MESSAGES_TO_SKIP = [
    '[我已拍下，待付款]',
    '[你关闭了订单，钱款已原路退返]',
    '[不想宝贝被砍价?设置不砍价回复  ]',
    'AI正在帮你回复消息，不错过每笔订单',
    '发来一条消息',
    '发来一条新消息',
    '卖家人不错？送Ta闲鱼小红花',
    '你人真不错，送你闲鱼小红花',
    '[你已确认收货，交易成功]',
    '[买家确认收货，交易成功]',  # 确认收货消息由评价请求统一触发，此处跳过自动回复
    '买家已确认收货，交易成功',
    '[你已发货]',
    '已发货',
    '[注意！小心假客服骗钱！]',
    '「我将「退货退款」修改为「退款」」',
    '订单已签收',
    '有蚂蚁森林能量可领',
    # 评价相关消息（评价请求消息需要单独处理自动评价）
    # '快给ta一个评价吧~' 需要单独处理，不在此处跳过
    # '快给ta一个评价吧～' 需要单独处理，不在此处跳过
    '[我完成了评价]',
    '我完成了评价',
    # 退款相关消息
    '[退款成功，钱款已原路退返]',
    '[买家申请退款]',
    '[卖家同意退款]',
    # 系统提示消息
    '温馨提醒：商品信息近期有过变更',
    '查看商品详情',
]

# 自动发货触发关键词（参照旧框架utils.py）
# 这些消息应该触发自动发货，而不是自动回复
AUTO_DELIVERY_KEYWORDS = [
    '[我已付款，等待你发货]',
    '[已付款，待发货]',
    '我已付款，等待你发货',
    '[记得及时发货]',
    # 上门自提订单的付款提醒（自提单不会出现"等待你发货"文案），同样需要触发发货
    '[我已付款，请添加自提信息]',
    '我已付款，请添加自提信息',
]


def _normalize_system_message(message: str) -> str:
    return message.strip().strip('[]【】').replace(',', '，').strip()


_ORDER_PROGRESS_MESSAGES = {
    _normalize_system_message(message)
    for message in AUTO_DELIVERY_KEYWORDS + [
        '我已拍下，待付款', '买家已拍下，待付款', '买家已付款', '付款完成',
        '你已发货', '已发货',
    ]
}


def is_order_progress_message(message: str) -> bool:
    """仅合并下单到发货的交易提醒，退款等其他系统信息仍即时推送。"""
    return _normalize_system_message(message) in _ORDER_PROGRESS_MESSAGES


_SYSTEM_NOTIFICATION_MESSAGES = _ORDER_PROGRESS_MESSAGES | {
    _normalize_system_message(message)
    for message in SYSTEM_MESSAGES_TO_SKIP + ['快给ta一个评价吧~', '快给ta一个评价吧～']
}


def get_chat_notification_type(message: str, *, is_system_message: bool = False) -> str:
    """只按已识别的系统消息分类，图片、语音等买家消息仍属于普通聊天。"""
    if is_system_message or _normalize_system_message(message) in _SYSTEM_NOTIFICATION_MESSAGES:
        return "system"
    return "chat"
