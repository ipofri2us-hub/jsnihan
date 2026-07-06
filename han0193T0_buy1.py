"""
0193T0 (SK하이닉스 레버리지) 매일 시가 1주 매수 전략 평가용
- 매 실행 시(오전 9시 트리거 가정) 시가로 1주 매수 신호를 낸다.
- 임계값/매도 로직 없음 - 순수 매수 적립이 han0193T0.py 임계값 전략보다
  나은지 비교 평가하기 위한 별도 스크립트.
- DRY_RUN=True 인 동안은 실제 주문을 넣지 않고 신호/로그/텔레그램 알림만 남긴다.
- DRY_RUN=False 일 때는 신호가 뜨면 텔레그램으로 알리고, 텔레그램으로 "1"을 답장해야
  실제 주문이 나간다. (즉시 자동 주문 금지 - 사람 확인 게이트, cron 무인 실행 대응)
"""
import csv
import json
import os
import sys
import time
from datetime import datetime

from hanCore import get_access_token, APP_KEY, APP_SECRET, ACCT_NO, ACCT_CODE, BASE_URL
from han0193T0 import get_hashkey, place_order
import requests

from hanBalance import send_telegram, confirm_via_telegram

STOCK_CODE = os.getenv("TRADE_STOCK_CODE", "0193T0")
BUY_QTY = int(os.getenv("TRADE_BUY1_QTY", "1"))

DRY_RUN = os.getenv("TRADE_DRY_RUN", "1").strip() != "0"

STATE_FILE = os.path.join(os.path.dirname(__file__), "position", "han", "positions_0193T0_buy1.json")
LOG_FILE = os.path.join(os.path.dirname(__file__), "log", "han", "trade_log_0193T0_buy1.csv")


def get_open_price(token: str, code: str) -> dict:
    url = f"{BASE_URL}/uapi/domestic-stock/v1/quotations/inquire-price"
    headers = {
        "Content-Type": "application/json",
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "FHKST01010100",
    }
    params = {
        "FID_COND_MRKT_DIV_CODE": "J",
        "FID_INPUT_ISCD": code,
    }
    resp = requests.get(url, headers=headers, params=params)
    resp.raise_for_status()
    output = resp.json().get("output", {})
    return {
        "open_price": int(output.get("stck_oprc", 0)),
        "price": int(output.get("stck_prpr", 0)),
    }


def get_order_fill_price(token: str, odno: str) -> int:
    """주문체결조회로 실제 체결 평균가를 가져온다. 못 찾으면 0을 반환한다."""
    today = datetime.now().strftime("%Y%m%d")
    url = f"{BASE_URL}/uapi/domestic-stock/v1/trading/inquire-daily-ccld"
    headers = {
        "Content-Type": "application/json",
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "TTTC0081R",
        "custtype": "P",
    }
    params = {
        "CANO": ACCT_NO,
        "ACNT_PRDT_CD": ACCT_CODE,
        "INQR_STRT_DT": today,
        "INQR_END_DT": today,
        "SLL_BUY_DVSN_CD": "00",
        "INQR_DVSN": "00",
        "PDNO": "",
        "CCLD_DVSN": "00",
        "ORD_GNO_BRNO": "",
        "ODNO": odno,
        "INQR_DVSN_3": "00",
        "INQR_DVSN_1": "",
        "CTX_AREA_FK100": "",
        "CTX_AREA_NK100": "",
    }
    for _ in range(5):
        resp = requests.get(url, headers=headers, params=params)
        resp.raise_for_status()
        for row in resp.json().get("output1", []):
            if row.get("odno") == odno and int(row.get("tot_ccld_qty", 0)) > 0:
                return int(float(row.get("avg_prvs", 0)))
        time.sleep(1)
    return 0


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
    with open(LOG_FILE, "a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(row.keys()))
        if is_new:
            writer.writeheader()
        writer.writerow(row)


def main():
    qty = int(sys.argv[1]) if len(sys.argv) > 1 else BUY_QTY
    manual = len(sys.argv) > 1

    now = datetime.now()
    print(f"[{now}] dryrun={DRY_RUN} qty={qty} manual={manual}")
    if not manual and now.weekday() >= 5:
        print(f"[{now}] 주말이라 건너뜀")
        return

    token = get_access_token()
    info = get_open_price(token, STOCK_CODE)
    open_price = info["open_price"]

    positions = load_positions()

    action = "NONE"
    summary = (
        f"<b>0193T0 매수 ({now.strftime('%Y-%m-%d %H:%M')})</b>\n"
        f"시가: {open_price:,}원 / 매수수량: {qty}주\n"
        f"누적 보유: {len(positions)}주 → {len(positions) + qty}주"
    )

    fill_price = info["price"]  # DRY_RUN/취소 시에는 현재가로 근사

    if DRY_RUN:
        action = "DRY_RUN"
        send_telegram(summary + "\n[모의] BUY (실주문 없음)")
        positions.append({"date": now.strftime("%Y-%m-%d"), "price": fill_price, "qty": qty})
        save_positions(positions)
    else:
        proceed = confirm_via_telegram(summary + "\nBUY 실주문 대기 중")
        if proceed:
            result = place_order(token, STOCK_CODE, "BUY", qty)
            action = "EXECUTED"
            odno = result.get("output", {}).get("ODNO") or result.get("output", {}).get("odno", "")
            fill_price = get_order_fill_price(token, odno) or fill_price
            positions.append({"date": now.strftime("%Y-%m-%d"), "price": fill_price, "qty": qty})
            save_positions(positions)
            send_telegram(f"BUY 주문 체결 요청 완료: {qty}주 @ {fill_price:,}원\n{result.get('msg1', '')}")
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
