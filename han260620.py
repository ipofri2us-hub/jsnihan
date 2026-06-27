import os
import requests
from datetime import datetime

from hantu_balance import get_access_token, get_balance

TOKEN = os.getenv("CHAT_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")


def send_telegram(text):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}
    try:
        requests.post(url, data=payload)
    except Exception as e:
        print(f"[{datetime.now()}] 텔레그램 전송 에러: {e}")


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
