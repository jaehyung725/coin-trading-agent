# 비트코인 모의매매 AI 에이전트 공개 데모

로그인 없이 업비트 원화 마켓 시세와 차트를 볼 수 있습니다. 계정으로 로그인하면 시장가·지정가 현물 주문과 레버리지 롱을 연습할 수 있습니다. 거래소 API 키 없이 가상 자금으로 모의 체결합니다. 이메일로 로그인하면 첫 접속 때 100만 원을 받고, 다시 로그인하면 잔고, 주문, 체결, 포지션과 손익을 이어서 확인할 수 있습니다.

## Supabase 설정

1. Supabase 프로젝트의 SQL Editor에서 [계좌 저장 테이블 SQL](supabase/paper_accounts.sql)을 실행합니다.
2. Authentication에서 이메일 가입과 **Confirm email**을 활성화하고 아래의 가입 인증 코드 메일 템플릿을 설정합니다. Site URL에는 배포된 Streamlit 앱 주소를 지정합니다.
3. 로컬에서는 [.streamlit/secrets.example.toml](.streamlit/secrets.example.toml)을 `.streamlit/secrets.toml`로 복사하고 프로젝트 URL, publishable key, secret key를 입력합니다. Streamlit Community Cloud에서는 앱 설정의 **Secrets**에 같은 형식으로 입력합니다. 실제 키는 Git에 올리지 않습니다.

## 일반 사용자에게 가입 확인 메일 보내기

Supabase 기본 메일 서비스는 Organization 멤버에게만 발송합니다. 일반 사용자에게 보낼 때는 [Supabase Custom SMTP](https://supabase.com/docs/guides/auth/auth-smtp)를 설정합니다. 예를 들어 Brevo 무료 플랜은 하루 300건의 발송을 포함합니다.

1. Brevo에서 발신 주소를 등록하고 발신 도메인을 인증합니다. **Settings → SMTP & API**에서 SMTP 로그인 값을 확인하고 SMTP 키를 생성합니다. [Brevo SMTP 안내](https://help.brevo.com/hc/en-us/articles/7924908994450-Send-transactional-emails-using-Brevo-SMTP)
2. Supabase 프로젝트의 Authentication에서 **Custom SMTP**를 켭니다. 발신 이메일에는 Brevo에 등록한 주소를, Host에는 `smtp-relay.brevo.com`을, Port에는 `587`을 입력합니다. Username은 Brevo의 SMTP 로그인 값, Password는 SMTP 키입니다. SMTP 키는 Supabase에 직접 입력합니다.
3. **Confirm email**을 켜고 **URL Configuration → Site URL**을 사용자가 열 수 있는 앱 주소로 설정합니다. 공개 배포 후에는 실제 Streamlit 주소를 사용합니다.
4. **Authentication → Emails → Confirm sign up**의 제목을 `모의매매 앱 회원가입 인증 코드`로, 본문을 아래와 같이 저장합니다. [Supabase 이메일 템플릿 문서](https://supabase.com/docs/guides/auth/auth-email-templates)
5. Supabase Organization에 등록되지 않은 본인 이메일로 앱에서 가입합니다. 받은 코드를 회원가입 화면에 입력하면 자동으로 로그인됩니다. 초기 잔고 100만 원이 보이는지 확인합니다.

```html
<h2>모의매매 앱 회원가입</h2>
<p>회원가입 화면에 아래 일회용 인증 코드를 입력해 주세요.</p>
<p><strong>{{ .Token }}</strong></p>
<p>회원가입을 요청하지 않았다면 이 메일을 무시해 주세요.</p>
```

## 비밀번호 찾기와 회원탈퇴

Supabase **Authentication → Emails → Reset password**의 본문을 아래와 같이 저장합니다. 비밀번호 찾기에서 받은 코드를 앱에 입력합니다.

```html
<h2>모의매매 앱 비밀번호 재설정</h2>
<p>앱의 비밀번호 찾기 화면에 아래 코드를 입력하세요.</p>
<p>{{ .Token }}</p>
```

로그인한 일반 회원은 사이드바의 **내 계정**에서 비밀번호를 변경하거나 탈퇴할 수 있습니다. 탈퇴를 확정하면 Supabase 계정과 함께 기존 테이블의 외래키 규칙에 따라 모의계좌 기록도 삭제됩니다.

## 관리자 계정 생성

Supabase 프로젝트에 앱 관리자를 처음 한 번 생성하려면 로컬 프로젝트에서 아래 명령을 실행합니다.

```bash
.venv/bin/python provision_admin.py
```

초기 비밀번호 입력 창에 요청한 비밀번호를 두 번 입력합니다. 앱에서 아이디 `admin`으로 로그인한 뒤, 명령이 출력한 초기 설정 코드로 본인임을 확인하고 12자 이상의 새 비밀번호를 설정합니다. 초기 설정을 끝내면 거래 화면과 **내 계정** 메뉴를 사용할 수 있습니다. 관리자 권한은 Supabase의 서버 관리 메타데이터에 저장되며 일반 회원가입으로 부여되지 않습니다.

## 자체 테스트

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## 로컬 실행

Python 3.10 이상에서 실행합니다.

```bash
python -m pip install -r requirements.txt
python -m streamlit run dashboard.py
```

기본 주소는 `http://127.0.0.1:8501`입니다. 업비트 시세와 Supabase 연결에는 인터넷 접속이 필요합니다.

## 상시 모의매매 실행

Streamlit과 별도로 프로젝트 폴더에서 작업 프로세스를 실행합니다. 두 프로세스는 같은 Supabase 프로젝트 설정을 사용합니다.

```bash
.venv/bin/python auto_runner.py
```

자동매매는 예약을 확정한 코인과 전략에서만 실행합니다. 규칙 기반 전략은 마감된 1시간봉과 1분봉을 사용해 롱·숏 진입을 판단합니다. 예약에서 선택한 레버리지와 가용 현금 사용 비율을 적용하며, 비율에는 진입 증거금과 수수료가 포함됩니다. 예약을 종료하면 새 판단과 체결이 멈추고 기존 포지션은 유지됩니다.

**과거 수익률 분석**에서는 매매 전략을 선택해 최근 1시간봉으로 검증합니다. 기본값은 현물과 가용 현금 20%이며 분석용 레버리지와 현금 비율은 예약 설정과 별도로 선택할 수 있습니다.

**자동매매 실시간 성과 → 전략 계좌 초기화**에서 **선택한 전략** 또는 **이 코인의 모든 전략**을 선택하고 확인하면 대상 계좌를 각각 가상 자금 100만 원으로 초기화합니다. 포지션과 누적 기록도 초기화됩니다. 대상에 진행 중인 예약이 있으면 예약을 먼저 종료해야 하며, 이미 저장된 완료 보고서는 계속 조회할 수 있습니다.

같은 호스트에서 앱과 작업 프로세스를 실행하면 화면에서 작업 프로세스 상태를 확인할 수 있습니다. 서로 다른 실행 환경에서는 상태 파일을 공유하는 경로를 두 프로세스의 `COIN_AUTO_HEARTBEAT` 환경 변수에 지정합니다. 운영 환경에서는 작업 프로세스가 종료되면 다시 실행되도록 서비스 관리자를 설정합니다.

한 번의 점검만 실행하려면 `auto_runner.py --once`를 사용합니다.

### 완전 자동 매매 (AI 에이전트) 설정

[OpenAI API 키 페이지](https://platform.openai.com/api-keys)에서 프로젝트 키를 발급합니다. 기존 `.streamlit/secrets.toml`에 다음 섹션을 추가합니다.

```toml
[openai]
api_key = "YOUR_OPENAI_API_KEY"
model = "gpt-4.1-mini"
```

배포 환경에서는 양쪽 프로세스에 `OPENAI_API_KEY`와 선택 사항인 `OPENAI_MODEL`을 환경 변수로 지정할 수 있습니다. 환경 변수에 값이 있으면 해당 값이 우선합니다. 실제 키는 버전 관리에 추가하지 않습니다.

설정을 저장한 후 Streamlit과 `auto_runner.py`를 다시 시작합니다. 자동매매 예약에서 **완전 자동 매매 (AI 에이전트)**를 선택하고 예약합니다. 활성화한 종목·전략마다 5분 간격으로 마감 차트, 지표, 현재 포지션을 OpenAI에 보냅니다. 모델은 새 포지션마다 레버리지(2·5·10·20배)와 진입에 쓸 가용 현금 비율(20·40·60·80·100%, 수수료 포함)도 결정합니다. 선택값과 판단 근거는 **선택 전략 판단·체결 내역**에 표시합니다. API 사용량에 따라 비용이 발생합니다. 모델 응답을 받지 못하면 모델 신호를 대기 처리하며, 시세를 확인할 수 있는 동안 손절·익절·청산은 1분 단위로 계속 검사합니다.

## AI 자동매매 보고서와 운영 로그

자동매매 성과 화면에서 **자동매매 보고서 작성**을 누르면 현재 코인에서 기록을 보유한 모든 전략의 성과를 집계합니다. **전체 전략 보고서 다운로드 (.html)** 파일에는 전략별 AI 평가, 수익률 차트와 시간별 데이터, 운영 집계, 주요 거래와 전체 체결·판단 기록이 포함됩니다. 수익은 빨간색, 손실은 파란색으로 표시합니다. 보고서는 생성 시점의 기록을 사용하고, 설정된 경우 각 전략의 AI 평가를 한 번 요청합니다. OpenAI 호출에 실패하더라도 수치 보고서는 확인할 수 있습니다.

앱과 작업 프로세스는 기본적으로 `.cache/logs/dashboard.log`와 `.cache/logs/worker.log`에 시작, 주요 동작, 오류를 기록합니다. 로그가 2MB에 도달하면 순환시키고 이전 파일은 최대 3개까지 보관합니다. 다른 위치에 저장하려면 실행 환경에 `COIN_LOG_DIR`를 지정하세요. 배포 서버에서 로그를 오래 보관하려면 해당 경로를 영구 볼륨으로 지정합니다.

## 계좌 저장 방식

Streamlit 서버는 Supabase Auth에서 확인한 사용자 ID로 본인 계좌만 조회합니다. 각 사용자의 기존 SQLite 계좌 파일을 압축해 Supabase PostgreSQL의 한 행에 저장하며, 잔고와 기록을 함께 갱신합니다. 다른 창에서 변경이 먼저 저장되면 오래된 변경은 거절됩니다. 기존 익명 세션의 임시 계좌는 로그인 계좌에 이전되지 않습니다. 지정가 체결과 레버리지 청산 시세 확인은 앱에서 해당 계좌 화면이 갱신될 때 수행됩니다.

## 회원별 자동매매 예약 및 비교 보고서

1. Streamlit Community Cloud에 `dashboard.py`를 배포하고 앱의 **Settings → Secrets**에 `[supabase]` 및 `[openai]` 설정을 입력합니다.
2. 상시 실행 가능한 서버에 같은 버전의 프로젝트와 설정을 설치하고 `.venv/bin/python auto_runner.py`를 프로젝트 디렉터리에서 실행합니다. 운영 환경에서는 서비스 관리자로 프로세스를 등록하고 서버 부팅 및 장애 후 자동 재시작을 설정합니다. 작업 프로세스는 약 30초 간격으로 회원별 계좌와 예약을 확인합니다.
3. 회원은 **예약할 코인**, **종료 날짜·시간 (KST)**, **예약할 매매 전략**을 선택하고 **자동매매 예약**을 누릅니다. 여러 코인을 동시에 예약할 수 있으며, 같은 코인은 한 번에 한 건만 예약할 수 있습니다. 규칙 기반 전략에는 동일한 예약 레버리지와 가용 현금 비율을 적용합니다. AI 에이전트는 진입마다 두 값을 직접 결정합니다.
4. 예약이 끝나면 작업 프로세스가 해당 코인의 전략을 중지하고 보고서를 저장합니다. **지금 예약 종료하고 보고서 받기**를 누르면 현재 시각까지의 기록으로 즉시 보고서를 저장합니다. 기존 포지션은 유지됩니다.
5. **전략 비교 보고서 보기**에서 완료 날짜(KST), 코인 종목, 예약 건 순서로 고릅니다. 정상 완료와 중간 종료 모두 건별로 저장됩니다. **전체 코인 → 이 날짜 전체**를 선택하면 그날의 모든 예약을 하나의 파일로 받을 수 있습니다. **보고서 다운로드**는 `KRW-BTC_261205.html`과 같이 종목과 완료일을 사용하며, 같은 코인이 하루에 여러 번 종료됐으면 두 번째부터 `_02`, `_03` 순번을 붙입니다. 체결·판단 기록은 예약 구간 기준이고 수익률은 전략별 초기 자금 대비 누적 수익률입니다. HTML에서도 각 표를 필터링할 수 있습니다.

상시 작업 프로세스를 운영할 때는 같은 Supabase 프로젝트에 수동 GitHub Actions 작업을 중복 실행하지 마세요. 앱과 작업 프로세스는 동일한 Supabase 계좌에 보고서를 저장합니다.

Linux 운영 서버에서 systemd를 사용한다면 아래처럼 서비스를 등록할 수 있습니다. 사용자와 프로젝트 경로는 운영 서버에 맞게 바꿉니다. 프로젝트 디렉터리의 `.streamlit/secrets.toml`은 서비스 사용자만 읽을 수 있도록 설정합니다.

```ini
# /etc/systemd/system/coin-trading-worker.service
[Unit]
Description=Coin trading paper strategy worker
After=network-online.target
Wants=network-online.target

[Service]
User=coinworker
WorkingDirectory=/opt/coin-trading-agent
ExecStart=/opt/coin-trading-agent/.venv/bin/python /opt/coin-trading-agent/auto_runner.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now coin-trading-worker
sudo systemctl status coin-trading-worker
```
