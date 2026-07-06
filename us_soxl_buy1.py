"""
SOXL 매일 시가 1주 매수 전략 평가용 - han0193T0_buy1.py의 미국판
- 매 실행 시(미국 정규장 시가 근접 시각 트리거 가정) 시가 기준 1주 매수 신호를 낸다.
- 임계값/매도 로직 없음 - 순수 매수 적립이 us_soxl.py 임계값 전략보다
  나은지 비교 평가하기 위한 별도 스크립트.
- DRY_RUN=True(기본값) 인 동안은 실제 주문을 넣지 않고 신호/로그/텔레그램 알림만 남긴다.
- DRY_RUN=False 일 때는 신호가 뜨면 텔레그램으로 알리고, 텔레그램으로 "1"을 답장해야
  실제 주문이 나간다. (즉시 자동 주문 금지 - 사람 확인 게이트, cron 무인 실행 대응)
"""
import csv
import json
import os
import sys
from datetime import datetime

import requests

from hanCore import get_access_token, APP_KEY, APP_SECRET, BASE_URL
from us_soxl_shannon82 import (
    place_us_order,
    get_us_order_fill_price,
    QUOTE_EXCD_CANDIDATES,
    QUOTE_TO_ORDER_EXCG,
)
from hanBalance import send_telegram, confirm_via_telegram

STOCK_CODE = os.getenv("US_SOXL_STOCK_CODE", "SOXL")
BUY_QTY = int(os.getenv("US_SOXL_BUY1_QTY", "1"))

DRY_RUN = os.getenv("US_SOXL_DRY_RUN", "1").strip() != "0"

STATE_FILE = os.path.join(os.path.dirname(__file__), "position", "us", "positions_us_soxl_buy1.json")
LOG_FILE   = os.path.join(os.path.dirname(__file__), "log", "us", "trade_log_us_soxl_buy1.csv")

LOG_FIELDS = ["datetime", "open_price", "fill_price", "action", "qty", "units_held_after", "dry_run", "manual"]


def get_us_open_price(token: str, symbol: str) -> dict:
    """해외주식 현재가상세 조회 (시가 포함). 거래소코드(NAS/NYS/AMS)를 순서대로 시도한다."""
    url = f"{BASE_URL}/uapi/overseas-price/v1/quotations/price-detail"
    headers = {
        "Content-Type": "application/json",
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "HHDFS76200200",
    }
    for excd in QUOTE_EXCD_CANDIDATES:
        params = {"AUTH": "", "EXCD": excd, "SYMB": symbol}
        resp = requests.get(url, headers=headers, params=params)
        resp.raise_for_status()
        output = resp.json().get("output", {})
        if output.get("rsym"):
            return {
                "open_price": float(output.get("open", 0)),
                "price": float(output.get("last", 0)),
                "ovrs_excg_cd": QUOTE_TO_ORDER_EXCG[excd],
            }
    raise RuntimeError(f"{symbol} 시가 조회 실패 (NAS/NYS/AMS 모두 실패)")


def load_positions() -> list:
    if not os.path.exists(STATE_FILE):
        return []
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_positions(positions: list):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(positions, f, ensure_ascii=False, indent=2)


def log_trade(row: dict):
    is_new = not os.path.exists(LOG_FILE)
    full_row = {k: row.get(k, "") for k in LOG_FIELDS}
    with open(LOG_FILE, "a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        if is_new:
            writer.writeheader()
        writer.writerow(full_row)


def main():
    qty = int(sys.argv[1]) if len(sys.argv) > 1 else BUY_QTY
    manual = len(sys.argv) > 1

    now = datetime.now()
    print(f"[{now}] dryrun={DRY_RUN} qty={qty} manual={manual}")
    if not manual and now.weekday() == 6:  # 일요일만 건너뜀 (토요일 새벽 = 미국 금요일 장)
        print(f"[{now}] 일요일이라 건너뜀")
        return

    token = get_access_token()
    info = get_us_open_price(token, STOCK_CODE)
    open_price   = info["open_price"]
    ovrs_excg_cd = info["ovrs_excg_cd"]

    positions = load_positions()

    action = "NONE"
    summary = (
        f"<b>SOXL 매수 ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
        f"시가: ${open_price:,.2f} / 매수수량: {qty}주\n"
        f"누적 보유: {len(positions)}주 → {len(positions) + qty}주"
    )

    fill_price = info["price"]  # DRY_RUN/취소/실패 시에는 현재가로 근사

    if DRY_RUN:
        action = "DRY_RUN"
        send_telegram(summary + "\n[모의] BUY (실주문 없음)")
        positions.append({"date": now.strftime("%Y-%m-%d"), "price": fill_price, "qty": qty})
        save_positions(positions)
    else:
        proceed = confirm_via_telegram(summary + "\nBUY 실주문 대기 중")
        if proceed:
            result = place_us_order(token, ovrs_excg_cd, STOCK_CODE, "BUY", qty, fill_price)
            if result.get("rt_cd") == "0":
                action = "EXECUTED"
                odno = result.get("output", {}).get("ODNO") or result.get("output", {}).get("odno", "")
                fill_price = get_us_order_fill_price(token, odno) or fill_price
                positions.append({"date": now.strftime("%Y-%m-%d"), "price": fill_price, "qty": qty})
                save_positions(positions)
                send_telegram(f"BUY 주문 체결 요청 완료: {qty}주 @ ${fill_price:,.2f}\n{result.get('msg1', '')}")
            else:
                action = "FAILED"
                send_telegram(f"BUY 주문 실패: {result.get('msg1', '')}")
        else:
            action = "CANCELLED"
            send_telegram("사용자가 주문을 취소했습니다.")

    log_trade({
        "datetime": now.strftime("%Y-%m-%d %H:%M:%S"),
        "open_price": open_price,
        "fill_price": fill_price,
        "action": action,
        "qty": qty,
        "units_held_after": len(positions),
        "dry_run": DRY_RUN,
        "manual": manual,
    })

    print(summary)
    print(f"action={action} qty={qty} units_held_after={len(positions)}")


if __name__ == "__main__":
    main()
