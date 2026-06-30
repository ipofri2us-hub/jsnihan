import os
import time
import requests
from datetime import datetime

from hanCore import get_access_token, get_balance

TOKEN = os.getenv("CHAT_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")


def send_telegram(text):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}
    try:
        requests.post(url, data=payload)
    except Exception as e:
        print(f"[{datetime.now()}] 텔레그램 전송 에러: {e}")


def _get_telegram_updates(offset=None):
    url = f"https://api.telegram.org/bot{TOKEN}/getUpdates"
    params = {"timeout": 0}
    if offset is not None:
        params["offset"] = offset
    resp = requests.get(url, params=params, timeout=10)
    resp.raise_for_status()
    return resp.json().get("result", [])


def confirm_via_telegram(message: str, timeout_sec: int = 300, poll_interval: int = 5) -> bool:
    """텔레그램으로 메시지를 보내고, CHAT_ID로부터 "1" 답장이 올 때까지 대기한다.
    timeout_sec 안에 "1"이 오지 않으면 False (취소)를 반환한다."""
    updates = _get_telegram_updates()
    offset = (updates[-1]["update_id"] + 1) if updates else None

    send_telegram(message + "\n\n진행하려면 텔레그램으로 1 을 입력해서 답장하세요.")

    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        time.sleep(poll_interval)
        updates = _get_telegram_updates(offset=offset)
        for u in updates:
            offset = u["update_id"] + 1
            msg = u.get("message", {})
            text = (msg.get("text") or "").strip()
            chat_id = str(msg.get("chat", {}).get("id", ""))
            if chat_id == str(CHAT_ID) and text == "1":
                return True
    return False


def build_balance_message(data: dict) -> str:
    output2 = data.get("output2", [{}])[0]
    holdings = data.get("output1", [])

    deposit   = int(output2.get("dnca_tot_amt", 0))
    withdraw  = int(output2.get("nxdy_excc_amt", 0))
    total_amt = int(output2.get("tot_evlu_amt", 0))
    pnl_amt   = int(output2.get("evlu_pfls_smtl_amt", 0))
    pchs_amt  = max(float(output2.get("pchs_amt_smtl_amt", 1)), 1)
    pnl_rate  = float(pnl_amt) / pchs_amt * 100

    now = datetime.now()
    lines = [
        f"<b>📊 계좌잔고 ({now.strftime('%Y-%m-%d %H:%M')})</b>",
        f"예수금: {deposit:,}원",
        f"D+2 출금가능: {withdraw:,}원",
        f"총평가금액: <b>{total_amt:,}원</b>",
        f"총손익금액: {pnl_amt:,}원",
        f"총수익률: {pnl_rate:+.2f}%",
        "",
    ]

    if holdings:
        lines.append("<b>보유 종목</b>")
        for h in holdings:
            name = h.get("prdt_name", "")
            qty  = int(h.get("hldg_qty", 0))
            cur  = int(h.get("prpr", 0))
            pnl  = int(h.get("evlu_pfls_amt", 0))
            rate = float(h.get("evlu_erng_rt", 0))
            lines.append(f"{name} {qty:,}주 / 현재가 {cur:,}원 / 손익 {pnl:,}원 ({rate:+.2f}%)")
    else:
        lines.append("보유 종목 없음")

    return "\n".join(lines)


def main():
    print("액세스 토큰 발급 중...")
    token = get_access_token()
    print("잔고 조회 중...")
    data = get_balance(token)

    rt_cd = data.get("rt_cd")
    if rt_cd != "0":
        send_telegram(f"⚠️ 잔고 조회 오류: {data.get('msg_cd')} - {data.get('msg1')}")
        return

    message = build_balance_message(data)
    send_telegram(message)
    print("텔레그램 전송 완료")


if __name__ == "__main__":
    main()
