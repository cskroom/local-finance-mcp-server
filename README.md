# Local Finance MCP (행정안전부 지방재정365 원격 MCP 서버)

행정안전부 **지방재정365 OpenAPI**를 연동해 전국 지방자치단체의 예산, 세부사업별 집행현황, 재정자립도, 채무비율, 결산 데이터를 실시간 조회하는 Streamable HTTP MCP 서버입니다.

## 주요 도구
- `list_local_finance_services`: 주요 지방재정365 서비스코드 및 파라미터 안내
- `search_local_governments`: 회계연도별 광역(`wa_laf_cd`)·기초(`laf_cd`) 자치단체 코드 검색 (`JEDHI`)
- `get_expenditure_budget_by_function`: 구조별·기능별 세출예산 조회 (`AIDFA`)
- `get_detailed_project_execution`: 세부사업별 세출현황 및 집행률 조회 (`QWGJK`)
- `get_fiscal_indicators`: 재정자립도(`JFIED`), 채무비율(`HEDFC`), 세입·세출 결산(`CDDFA`, `GGNSE`, `FIACRV`) 조회
- `query_lofin_service`: 지방재정365 146종 임의 서비스코드 직접 호출

## 필수 환경변수 (Render 설정)
- `LOFIN_API_KEY`: 지방재정365(https://www.lofin365.go.kr) 회원가입 -> 로그인 -> 마이페이지 -> 인증키발급에서 발급받은 무료 OpenAPI 인증키 (키 1개로 146종 전체 사용 가능)

## 엔드포인트
- 헬스체크: `GET /health`
- MCP 연결: `POST /mcp` (Streamable HTTP)
