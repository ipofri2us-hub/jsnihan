import os
import requests
from datetime import datetime
from dotenv import load_dotenv

ENV_PATH = os.getenv("ENV_PATH") or os.path.join(os.path.expanduser("~"), ".config", "jsnihan", ".env")
load_dotenv(ENV_PATH)

APP_KEY    = os.getenv("HANTU_APP_KEY")
APP_SECRET = os.getenv("HANTU_APP_SECRET")
ACCT_NO    = os.getenv("HANTU_ACCOUNT_NO")   # "43143877"
ACCT_CODE  = os.getenv("HANTU_ACCOUNT_CODE") # "29"

BASE_URL = "https://openapi.koreainvestment.com:9443"


def get_access_token() -> str:
    url = f"{BASE_URL}/oauth2/tokenP"
    body = {
        "grant_type": "client_credentials",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
    }
    resp = requests.post(url, json=body)
    resp.raise_for_status()
    return resp.json()["access_token"]


def get_balance(token: str) -> dict:
    url = f"{BASE_URL}/uapi/domestic-stock/v1/trading/inquire-balance"
    headers = {
        "Content-Type": "application/json",
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "TTTC8434R",   # 실전: TTTC8434R / 모의: VTTC8434R
        "custtype": "P",
    }
    params = {
        "CANO": ACCT_NO,
        "ACNT_PRDT_CD": ACCT_CODE,
        "AFHR_FLPR_YN": "N",
        "OFL_YN": "",
        "INQR_DVSN": "02",      # 02: 종목별
        "UNPR_DVSN": "01",
        "FUND_STTL_ICLD_YN": "N",
        "FNCG_AMT_AUTO_RDPT_YN": "N",
        "PRCS_DVSN": "01",      # 01: 전일매매 포함
        "CTX_AREA_FK100": "",
        "CTX_AREA_NK100": "",
    }
    resp = requests.get(url, headers=headers, params=params)
    resp.raise_for_status()
    return resp.json()


def format_balance(data: dict) -> str:
    output2 = data.get("output2", [{}])[0]
    holdings = data.get("output1", [])
    lines = []

    lines.append("=" * 60)
    lines.append(f"예수금       : {int(output2.get('dnca_tot_amt', 0)):>15,} 원")
    lines.append(f"D+2 출금가능 : {int(output2.get('nxdy_excc_amt', 0)):>15,} 원")
    lines.append(f"총평가금액   : {int(output2.get('tot_evlu_amt', 0)):>15,} 원")
    lines.append(f"총손익금액   : {int(output2.get('evlu_pfls_smtl_amt', 0)):>15,} 원")
    pchs = max(float(output2.get('pchs_amt_smtl_amt', 1)), 1)
    pnl  = float(output2.get('evlu_pfls_smtl_amt', 0))
    lines.append(f"총수익률     : {pnl / pchs * 100:>14.2f} %")
    lines.append("=" * 60)

    if not holdings:
        lines.append("보유 종목 없음")
        return "\n".join(lines)

    header = f"{'종목명':<14} {'보유수량':>8} {'평균단가':>10} {'현재가':>10} {'평가손익':>12} {'수익률':>7}"
    lines.append(header)
    lines.append("-" * len(header))
    for h in holdings:
        name = h.get("prdt_name", "")[:13]
        qty  = int(h.get("hldg_qty", 0))
        avg  = int(float(h.get("pchs_avg_pric", 0)))
        cur  = int(h.get("prpr", 0))
        pnl  = int(h.get("evlu_pfls_amt", 0))
        rate = float(h.get("evlu_erng_rt", 0))
        lines.append(f"{name:<14} {qty:>8,} {avg:>10,} {cur:>10,} {pnl:>12,} {rate:>6.2f}%")

    return "\n".join(lines)


def print_balance(data: dict):
    print(format_balance(data))


if __name__ == "__main__":
    print("액세스 토큰 발급 중...")
    token = get_access_token()
    print("잔고 조회 중...")
    data = get_balance(token)

    rt_cd = data.get("rt_cd")
    if rt_cd != "0":
        print(f"오류: {data.get('msg_cd')} - {data.get('msg1')}")
    else:
        text = format_balance(data)
        print(text)

        out_dir = os.path.join(os.path.dirname(__file__), "output", "han")
        os.makedirs(out_dir, exist_ok=True)
        fname = datetime.now().strftime("%Y%m%d_%H%M%S") + "_balance.txt"
        with open(os.path.join(out_dir, fname), "w", encoding="utf-8") as f:
            f.write(text)
        print(f"저장됨: output/{fname}")
