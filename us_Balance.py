import os
from datetime import datetime
import requests

from hanCore import get_access_token, APP_KEY, APP_SECRET, ACCT_NO, ACCT_CODE, BASE_URL
from hanBalance import send_telegram

OVRS_EXCG_CD = os.getenv("US_OVRS_EXCG_CD", "NASD")  # NASD: 나스닥/뉴욕/아멕스 미국 통합조회
TR_CRCY_CD   = os.getenv("US_TR_CRCY_CD", "USD")


def get_us_balance(token: str) -> dict:
    url = f"{BASE_URL}/uapi/overseas-stock/v1/trading/inquire-balance"
    headers = {
        "Content-Type": "application/json",
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "TTTS3012R",   # 실전: TTTS3012R / 모의: VTTS3012R
        "custtype": "P",
    }
    params = {
        "CANO": ACCT_NO,
        "ACNT_PRDT_CD": ACCT_CODE,
        "OVRS_EXCG_CD": OVRS_EXCG_CD,
        "TR_CRCY_CD": TR_CRCY_CD,
        "CTX_AREA_FK200": "",
        "CTX_AREA_NK200": "",
    }
    resp = requests.get(url, headers=headers, params=params)
    resp.raise_for_status()
    return resp.json()


def format_us_balance(data: dict) -> str:
    output2   = data.get("output2", {})
    holdings  = data.get("output1", [])
    lines = []

    lines.append("=" * 60)
    lines.append(f"외화매입금액 : {float(output2.get('frcr_pchs_amt1', 0)):>15,.2f} USD")
    lines.append(f"해외평가금액 : {float(output2.get('tot_evlu_pfls_amt', 0)):>15,.2f} USD")
    lines.append(f"평가손익금액 : {float(output2.get('ovrs_tot_pfls', 0)):>15,.2f} USD")
    lines.append(f"총수익률     : {float(output2.get('tot_pftrt', 0)):>14.2f} %")
    lines.append("=" * 60)

    if not holdings:
        lines.append("보유 종목 없음")
        return "\n".join(lines)

    header = f"{'종목명':<24} {'보유수량':>8} {'평균단가':>10} {'현재가':>10} {'평가손익':>12} {'수익률':>7}"
    lines.append(header)
    lines.append("-" * len(header))
    for h in holdings:
        name = h.get("ovrs_item_name", "")[:23]
        qty  = int(float(h.get("ovrs_cblc_qty", 0)))
        avg  = float(h.get("pchs_avg_pric", 0))
        cur  = float(h.get("now_pric2", 0))
        pnl  = float(h.get("frcr_evlu_pfls_amt", 0))
        rate = float(h.get("evlu_pfls_rt", 0))
        lines.append(f"{name:<24} {qty:>8,} {avg:>10,.2f} {cur:>10,.2f} {pnl:>12,.2f} {rate:>6.2f}%")

    return "\n".join(lines)


def build_us_balance_message(data: dict) -> str:
    output2  = data.get("output2", {})
    holdings = data.get("output1", [])

    pchs = float(output2.get("frcr_pchs_amt1", 0))
    evlu = float(output2.get("tot_evlu_pfls_amt", 0))
    pnl  = float(output2.get("ovrs_tot_pfls", 0))
    rate = float(output2.get("tot_pftrt", 0))

    now = datetime.now()
    lines = [
        f"<b>🇺🇸 해외주식 잔고 ({now.strftime('%Y-%m-%d %H:%M')})</b>",
        f"매입금액: ${pchs:,.2f}",
        f"평가금액: <b>${evlu:,.2f}</b>",
        f"평가손익: ${pnl:,.2f}",
        f"총수익률: {rate:+.2f}%",
        "",
    ]

    if holdings:
        lines.append("<b>보유 종목</b>")
        for h in holdings:
            name  = h.get("ovrs_item_name", "")
            qty   = int(float(h.get("ovrs_cblc_qty", 0)))
            cur   = float(h.get("now_pric2", 0))
            pnl_i = float(h.get("frcr_evlu_pfls_amt", 0))
            rate_i = float(h.get("evlu_pfls_rt", 0))
            lines.append(f"{name} {qty:,}주 / ${cur:,.2f} / 손익 ${pnl_i:,.2f} ({rate_i:+.2f}%)")
    else:
        lines.append("보유 종목 없음")

    return "\n".join(lines)


def main():
    print("액세스 토큰 발급 중...")
    token = get_access_token()
    print("해외주식 잔고 조회 중...")
    data = get_us_balance(token)

    rt_cd = data.get("rt_cd")
    if rt_cd != "0":
        send_telegram(f"⚠️ 해외주식 잔고 조회 오류: {data.get('msg_cd')} - {data.get('msg1')}")
        return

    text = format_us_balance(data)
    print(text)

    send_telegram(build_us_balance_message(data))
    print("텔레그램 전송 완료")

    out_dir = os.path.join(os.path.dirname(__file__), "output", "us")
    os.makedirs(out_dir, exist_ok=True)
    fname = datetime.now().strftime("%Y%m%d_%H%M%S") + "_balance.txt"
    with open(os.path.join(out_dir, fname), "w", encoding="utf-8") as f:
        f.write(text)
    print(f"저장됨: output/{fname}")


if __name__ == "__main__":
    main()
