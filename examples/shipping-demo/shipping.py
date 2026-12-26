"""연습용 배송비 계산기. 5만 원 이상이면 배송비가 무료다."""


def delivery_fee(amount):
    if amount < 0:
        raise ValueError("주문 금액은 0원 이상이어야 합니다.")
    return 0 if amount > 50000 else 3000
