import os
import requests
import json
from dotenv import load_dotenv

# 1. .env 파일로부터 환경변수 로드
load_dotenv()

class HantuAgent:
    def __init__(self):
        # [선택] 실전 계좌인 경우 아래 주소를 사용하세요.
        self.BASE_URL = "https://openapi.koreainvestment.com:9443"
        
        # [선택] 만약 모의투자 계좌용 키라면 아래 주소의 주석을 해제하세요.
        # self.BASE_URL = "https://openapivts.koreainvestment.com:29443"
        
        self.APP_KEY = os.getenv("HANTU_APP_KEY")
        self.APP_SECRET = os.getenv("HANTU_APP_SECRET")
        self.CANO = os.getenv("HANTU_ACCOUNT_NO")
        self.ACNT_PRDT_CD = os.getenv("HANTU_ACCOUNT_CODE")
        self.ACCESS_TOKEN = None

    def fetch_access_token(self):
        """한투 OpenAPI 인증에 필요한 6시간짜리 Access Token 발급"""
        url = f"{self.BASE_URL}/oauth2/tokenP"
        headers = {"content-type": "application/json"}
        data = {
            "grant_type": "client_credentials",
            "appkey": self.APP_KEY,
            "secretkey": self.APP_SECRET
        }
        res = requests.post(url, headers=headers, data=json.dumps(data))
        if res.status_code == 200:
            self.ACCESS_TOKEN = res.json()["access_token"]
            return self.ACCESS_TOKEN
        else:
            raise Exception(f"🔴 토큰 발급 실패: {res.text}")

    def get_account_balance(self):
        """계좌 잔고 및 보유 종목 리스트 조회"""
        if not self.ACCESS_TOKEN:
            self.fetch_access_token()
            
        url = f"{self.BASE_URL}/uapi/domestic-stock/v1/trading/inquire-balance"
        
        # 실전용 TR ID: TTTC8434R (모의투자인 경우 VTTC8434R로 변경 필요)
        tr_id = "TTTC8434R" 
        if "openapivts" in self.BASE_URL:
            tr_id = "VTTC8434R"

        headers = {
            "content-type": "application/json",
            "authorization": f"Bearer {self.ACCESS_TOKEN}",
            "appkey": self.APP_KEY,
            "secretkey": self.APP_SECRET,
            "tr_id": tr_id,
            "custtype": "P" # 개인 투자자 고정
        }
        
        # 연속조회 검색 조건 (기본값 세팅)
        params = {
            "CANO": self.CANO,
            "ACNT_PRDT_CD": self.ACNT_PRDT_CD,
            "AFHR_FLG": "N",            # 시간외단일가 여부 (N:기본)
            "OFR_CTX_AREA_FK100": "",   # 연속조회용 키 (공란)
            "OFR_CTX_AREA_NK100": ""    # 연속조회용 키 (공란)
        }
        
        res = requests.get(url, headers=headers, params=params)
        
        if res.status_code == 200:
            raw_data = res.json()
            self._print_refined_balance(raw_data)
            return raw_data
        else:
            print(f"🔴 잔고 조회 실패: {res.text}")
            return None

    def _print_refined_balance(self, data):
        """조회된 데이터를 알아보기 쉽게 가공하여 출력"""
        output1 = data.get("output1", []) # 보유 종목 리스트
        output2 = data.get("output2", []) # 계좌 종합 금액 정보
        
        print("\n" + "="*50)
        print("💰 [한투 에이전트 계좌 잔고 현황]")
        print("="*50)
        
        if output2:
            summary = output2[0]
            print(f"▪️ 총 평가금액: {int(summary['tot_evlu_amt']):,} 원")
            print(f"▪️ 주식 평가액: {int(summary['scts_evlu_amt']):,} 원")
            print(f"▪️ 예수금(현금): {int(summary['dnca_tot_amt']):,} 원")
            print(f"▪️ 총 손익금액: {int(summary['evlu_pfls_smtl_amt']):,} 원")
            print(f"▪️ 계좌 수익률: {summary['evlu_pfls_rt']}%")
            
        print("\n📊 [보유 주식 / ETF 내역]")
        print("-"*50)
        
        if not output1 or output1[0]['pdno'] == '':
            print("보유 중인 주식 종목이 없습니다.")
        else:
            for item in output1:
                # 종목 코드가 비어있는 데이터 제외
                if not item['pdno']: continue 
                
                print(f"▪️ {item['prdt_name']} ({item['pdno']})")
                print(f"  - 보유수량: {int(item['hldn_qty'])}주 | 매입단가: {int(item['pchr_avg_pric']):,}원")
                print(f"  - 현재가격: {int(item['prpr']):,}원 | 평가손익: {int(item['evlu_pfls_amt']):,}원 ({item['evlu_pfls_rt']}%)")
        print("="*50 + "\n")


# 스크립트 단독 실행 시 테스트
if __name__ == "__main__":
    try:
        agent = HantuAgent()
        agent.get_account_balance()
    except Exception as e:
        print(e)