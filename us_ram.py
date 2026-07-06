"""
RAM (Roundhill T-REX 2x Long DRAM Daily Target ETF) 변동률 7% 기반 시스템 트레이드 - us_soxl.py의 RAM판
- 매 실행 시(지정 시각 트리거) 전일대비 변동률을 조회
- -7% 이하: 1유닛(US_RAM_UNIT_AMOUNT, 기본 $300) 매수 신호 (유닛 수 제한 없음)
- +7% 이상: 1유닛 매도 신호. 실제 보유량은 로컬에서 추적하지 않고 증권사 주문 결과로만 판단한다
  (보유가 없으면 주문이 거부되고 action=FAILED로 로그/텔레그램에 남는다)
- DRY_RUN=True(기본값) 인 동안은 실제 주문을 넣지 않고 신호/로그/텔레그램 알림만 남긴다.
  최소 10거래일 로그를 검증한 뒤 US_RAM_DRY_RUN=0 으로 바꿔서 실거래로 전환할 것.
- DRY_RUN=False 일 때는 신호가 뜨면 텔레그램으로 알리고, US_RAM_CONFIRM=1이면 텔레그램으로 "1"을
  답장해야 실제 주문이 나간다. (us_ram_shannon82.py와 같은 RAM 잔고를 공유함 - 의도된 설계)
"""
import csv
import os
from datetime import datetime

from hanCore import get_access_token
from us_soxl_shannon82 import get_us_price_info, place_us_order, get_us_order_fill_price
from hanBalance import send_telegram, confirm_via_telegram

STOCK_CODE    = os.getenv("US_RAM_STOCK_CODE", "RAM")
THRESHOLD_PCT = float(os.getenv("US_RAM_THRESHOLD_PCT", "7.0"))
UNIT_AMOUNT   = float(os.getenv("US_RAM_UNIT_AMOUNT", "300"))  # USD

DRY_RUN       = os.getenv("US_RAM_DRY_RUN", "1").strip() != "0"
CONFIRM_TRADE = os.getenv("US_RAM_CONFIRM", "1").strip() != "0"  # 0=자동 실행
RUN_HOUR      = int(os.getenv("US_RAM_RUN_HOUR", "22"))  # KST 기준, 미국 정규장 시간대에 맞춰 조정할 것

LOG_FILE = os.path.join(os.path.dirname(__file__), "log", "us", "trade_log_us_ram.csv")

LOG_FIELDS = [
    "datetime", "prev_close", "price", "fill_price", "change_rate",
    "signal", "action", "qty", "reason", "dry_run",
]


def log_trade(row: dict):
    is_new = not os.path.exists(LOG_FILE)
    full_row = {k: row.get(k, "") for k in LOG_FIELDS}
    with open(LOG_FILE, "a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        if is_new:
            writer.writeheader()
        writer.writerow(full_row)


def main():
    now = datetime.now()
    print(f"[{now}] dryrun={DRY_RUN}")
    if now.weekday() == 6:  # 일요일만 건너뜀 (토요일 새벽 = 미국 금요일 장)
        print(f"[{now}] 일요일이라 건너뜀")
        return
    if now.hour != RUN_HOUR:
        print(f"[{now}] 지정된 실행 시각({RUN_HOUR}시)이 아니라 건너뜀")
        return

    token = get_access_token()
    info = get_us_price_info(token, STOCK_CODE)
    price = info["price"]
    prev_close = info["prev_close"]
    rate = info["change_rate"]
    ovrs_excg_cd = info["ovrs_excg_cd"]

    signal = "HOLD"
    action = "NONE"
    qty = 0

    if rate <= -THRESHOLD_PCT:
        signal = "BUY"
        qty = max(1, int(UNIT_AMOUNT // price))
        reason = (
            f"전일종가 ${prev_close:,.2f} → 현재가 ${price:,.2f}로 {rate:+.2f}% "
            f"(기준 -{THRESHOLD_PCT}% 이하) 하락, 1유닛 추가 매수"
        )
    elif rate >= THRESHOLD_PCT:
        signal = "SELL"
        qty = max(1, int(UNIT_AMOUNT // price))
        reason = (
            f"전일종가 ${prev_close:,.2f} → 현재가 ${price:,.2f}로 {rate:+.2f}% "
            f"(기준 +{THRESHOLD_PCT}% 이상) 상승, 1유닛 매도 (보유 없으면 주문 거부됨)"
        )
    else:
        reason = (
            f"전일종가 ${prev_close:,.2f} → 현재가 ${price:,.2f}, 변동률 {rate:+.2f}%로 "
            f"±{THRESHOLD_PCT}% 기준 미달이라 관망"
        )

    summary = (
        f"<b>📈 RAM 시스템 트레이드 ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
        f"전일종가: ${prev_close:,.2f} / 현재가: ${price:,.2f} / 전일대비: {rate:+.2f}%\n"
        f"신호: {signal}\n"
        f"판단근거: {reason}"
    )

    fill_price = price  # DRY_RUN/취소/실패 시에는 현재가로 근사

    if signal in ("BUY", "SELL"):
        if DRY_RUN:
            action = "DRY_RUN"
            send_telegram(summary + f"\n[모의] {signal} {qty}주 (실주문 없음)")
        else:
            if CONFIRM_TRADE:
                proceed = confirm_via_telegram(summary + f"\n{signal} {qty}주 실주문 대기 중")
            else:
                send_telegram(summary + f"\n[자동 실행] {signal} {qty}주")
                proceed = True
            if proceed:
                result = place_us_order(token, ovrs_excg_cd, STOCK_CODE, signal, qty, price)
                if result.get("rt_cd") == "0":
                    action = "EXECUTED"
                    odno = result.get("output", {}).get("ODNO") or result.get("output", {}).get("odno", "")
                    fill_price = get_us_order_fill_price(token, odno) or fill_price
                    send_telegram(f"✅ {signal} 주문 체결 요청 완료: {qty}주 @ ${fill_price:,.2f}\n{result.get('msg1', '')}")
                else:
                    action = "FAILED"
                    send_telegram(f"❌ {signal} 주문 실패: {result.get('msg1', '')}")
            else:
                action = "CANCELLED"
                send_telegram("⏹ 사용자가 주문을 취소했습니다.")
    else:
        send_telegram(summary)

    log_trade({
        "datetime": now.strftime("%Y-%m-%d %H:%M:%S"),
        "prev_close": prev_close,
        "price": price,
        "fill_price": fill_price,
        "change_rate": rate,
        "signal": signal,
        "action": action,
        "qty": qty,
        "reason": reason,
        "dry_run": DRY_RUN,
    })

    print(summary)
    print(f"action={action} qty={qty}")


if __name__ == "__main__":
    main()
