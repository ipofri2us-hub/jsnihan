"""
SOXL 1주 매도 (us_soxl_buy1.py 짝 스크립트) - han0193T0_sell1.py의 미국판
- 실행 시 1주 매도 신호를 내고, us_soxl_buy1.py와 같은 포지션/로그 파일을 공유한다.
- 보유 수량이 없으면 매도하지 않는다.
- DRY_RUN=True(기본값) 인 동안은 실제 주문을 넣지 않고 신호/로그/텔레그램 알림만 남긴다.
- DRY_RUN=False 일 때는 신호가 뜨면 텔레그램으로 알리고, 텔레그램으로 "1"을 답장해야
  실제 주문이 나간다. (즉시 자동 주문 금지 - 사람 확인 게이트, cron 무인 실행 대응)
"""
import os
import sys
from datetime import datetime

from hanCore import get_access_token
from us_soxl_shannon82 import place_us_order, get_us_order_fill_price
from us_soxl_buy1 import (
    STOCK_CODE,
    get_us_open_price,
    load_positions,
    save_positions,
    log_trade,
)
from hanBalance import send_telegram, confirm_via_telegram

SELL_QTY = int(os.getenv("US_SOXL_SELL1_QTY", "1"))
DRY_RUN  = os.getenv("US_SOXL_DRY_RUN", "1").strip() != "0"


def main():
    qty = int(sys.argv[1]) if len(sys.argv) > 1 else SELL_QTY
    manual = len(sys.argv) > 1

    now = datetime.now()
    print(f"[{now}] dryrun={DRY_RUN} qty={qty} manual={manual}")
    if not manual and now.weekday() == 6:  # 일요일만 건너뜀 (토요일 새벽 = 미국 금요일 장)
        print(f"[{now}] 일요일이라 건너뜀")
        return

    positions = load_positions()
    if len(positions) < qty:
        print(f"[{now}] 보유 {len(positions)}주 < 매도 요청 {qty}주, 건너뜀")
        return

    token = get_access_token()
    info = get_us_open_price(token, STOCK_CODE)
    open_price   = info["open_price"]
    fill_price   = info["price"]  # DRY_RUN/취소/실패 시에는 현재가로 근사
    ovrs_excg_cd = info["ovrs_excg_cd"]

    action = "NONE"
    summary = (
        f"<b>SOXL 매도 ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
        f"현재가: ${fill_price:,.2f} / 매도수량: {qty}주\n"
        f"누적 보유: {len(positions)}주 → {len(positions) - qty}주"
    )

    if DRY_RUN:
        action = "DRY_RUN"
        send_telegram(summary + "\n[모의] SELL (실주문 없음)")
        for _ in range(qty):
            positions.pop(0)
        save_positions(positions)
    else:
        proceed = confirm_via_telegram(summary + "\nSELL 실주문 대기 중")
        if proceed:
            result = place_us_order(token, ovrs_excg_cd, STOCK_CODE, "SELL", qty, fill_price)
            if result.get("rt_cd") == "0":
                action = "EXECUTED"
                odno = result.get("output", {}).get("ODNO") or result.get("output", {}).get("odno", "")
                fill_price = get_us_order_fill_price(token, odno) or fill_price
                for _ in range(qty):
                    positions.pop(0)
                save_positions(positions)
                send_telegram(f"SELL 주문 체결 요청 완료: {qty}주 @ ${fill_price:,.2f}\n{result.get('msg1', '')}")
            else:
                action = "FAILED"
                send_telegram(f"SELL 주문 실패: {result.get('msg1', '')}")
        else:
            action = "CANCELLED"
            send_telegram("사용자가 주문을 취소했습니다.")

    log_trade({
        "datetime": now.strftime("%Y-%m-%d %H:%M:%S"),
        "open_price": open_price,
        "fill_price": fill_price,
        "action": action,
        "qty": -qty if action != "NONE" else 0,
        "units_held_after": len(positions),
        "dry_run": DRY_RUN,
        "manual": manual,
    })

    print(summary)
    print(f"action={action} qty={qty} units_held_after={len(positions)}")


if __name__ == "__main__":
    main()
