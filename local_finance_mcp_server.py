"""
행정안전부 지방재정365 OpenAPI 원격 MCP 서버 (FastMCP / Streamable HTTP)

연동 공식 OpenAPI:
  - 행정안전부 지방재정365 OpenAPI (무료, 인증키 1개로 146종 전 API 사용 가능)
  - 인증키 발급: https://www.lofin365.go.kr (회원가입 -> 로그인 -> 마이페이지 -> 인증키발급)
  - 기본 엔드포인트: https://www.lofin365.go.kr/lf/hub/{SERVICE_CODE}
    (필요 시 구 엔드포인트 https://lofin.mois.go.kr/HUB/{SERVICE_CODE} 자동 폴백)

주요 제공 기능:
  1. 자치단체 코드 검색 (JEDHI) — 광역(wa_laf_cd)·기초(laf_cd) 코드 조회
  2. 구조별·기능별 세출예산 조회 (AIDFA)
  3. 세부사업별 세출현황 및 집행률 조회 (QWGJK)
  4. 핵심 재정지표·결산 조회 (재정자립도 JFIED, 예산대비 채무비율 HEDFC,
     회계별 세출결산 CDDFA, 기능별 세출결산 GGNSE, 재원별 세입결산 FIACRV)
  5. 지방재정365 146종 임의 서비스코드 직접 호출 (query_lofin_service)

환경변수:
  - LOFIN_API_KEY  (필수): 지방재정365 OpenAPI 인증키
  - HOST           (선택): 바인딩 호스트 (기본값 0.0.0.0)
  - PORT           (선택): 서비스 포트 (기본값 8000, Render/Cloud Run 자동 인식)
  - MCP_AUTH_TOKEN (선택): 설정 시 Authorization: Bearer <token> 검증 활성화
"""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import unquote

import httpx
import uvicorn
from fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse

KST = timezone(timedelta(hours=9))
DEFAULT_TIMEOUT = 30.0

LOFIN_PRIMARY_BASE = "https://www.lofin365.go.kr/lf/hub"
LOFIN_FALLBACK_BASE = "https://lofin.mois.go.kr/HUB"

LOFIN_SERVICE_CATALOG: List[Dict[str, Any]] = [
    {
        "code": "JEDHI",
        "name": "자치단체 코드 목록",
        "category": "기초코드",
        "params": ["fyr"],
        "description": "회계연도별 광역(wa_laf_cd) 및 기초(laf_cd) 지방자치단체 코드와 단체명 조회",
    },
    {
        "code": "AIDFA",
        "name": "구조별·기능별 세출예산",
        "category": "예산",
        "params": ["fyr", "wa_laf_cd", "laf_cd"],
        "description": "지자체별·분야별·부문별 세출예산 규모 조회",
    },
    {
        "code": "QWGJK",
        "name": "세부사업별 세출현황(집행)",
        "category": "예산집행",
        "params": ["fyr", "exe_ymd", "wa_laf_cd", "laf_cd"],
        "description": "전국 243개 지자체 회계별·세부사업별 예산현액, 지출액, 집행 현황 조회 (exe_ymd 기준 누계)",
    },
    {
        "code": "JFIED",
        "name": "재정자립도(최종)",
        "category": "재정지표",
        "params": ["fyr", "accnut_year"],
        "description": "지자체별 자체수입, 예산규모, 재정자립도(%) 조회",
    },
    {
        "code": "HEDFC",
        "name": "예산대비 채무비율",
        "category": "재정지표",
        "params": ["fyr", "accnut_year"],
        "description": "지자체별 채무잔액, 최종예산액, 예산대비 채무비율(%) 조회",
    },
    {
        "code": "CDDFA",
        "name": "회계별 단체별 세출결산",
        "category": "결산",
        "params": ["fyr", "accnut_year"],
        "description": "지자체별 일반회계·기타특별회계·공기업특별회계 세출결산액 조회",
    },
    {
        "code": "GGNSE",
        "name": "구조별·기능별 세출결산",
        "category": "결산",
        "params": ["fyr", "accnut_year"],
        "description": "지자체별 분야·정책사업·재무활동·행정운영경비 세출결산액 조회",
    },
    {
        "code": "FIACRV",
        "name": "재원별 회계별 세입결산",
        "category": "결산",
        "params": ["fyr", "accnut_year"],
        "description": "지자체별 세목·회계별(총계/순계) 세입결산액 조회",
    },
]

LOFIN_ERROR_GUIDE: Dict[str, str] = {
    "ERROR-290": "인증키가 유효하지 않습니다. Render 환경변수 LOFIN_API_KEY를 확인하세요.",
    "ERROR-300": "필수 요청 파라미터가 누락되었습니다. 회계연도(fyr) 등 필수값을 확인하세요.",
    "ERROR-310": "존재하지 않는 서비스코드입니다. 지방재정365 OpenAPI 서비스코드를 확인하세요.",
    "ERROR-336": "1회 최대 요청 건수(1,000건)를 초과했습니다. page_size를 1000 이하로 줄이세요.",
    "ERROR-337": "일별 API 호출 한도를 초과했습니다. 내일 다시 시도하세요.",
    "ERROR-500": "지방재정365 서버 내부 오류입니다. 잠시 후 다시 시도하세요.",
    "ERROR-600": "지방재정365 데이터베이스 연결 오류입니다. 잠시 후 다시 시도하세요.",
    "ERROR-601": "지방재정365 SQL 처리 오류입니다. 파라미터 형식을 확인하세요.",
}

INDICATOR_CODE_MAP: Dict[str, str] = {
    "fiscal_independence": "JFIED",
    "debt_ratio": "HEDFC",
    "expenditure_settlement_account": "CDDFA",
    "expenditure_settlement_function": "GGNSE",
    "revenue_settlement": "FIACRV",
}

mcp = FastMCP(
    name="Local Finance MCP",
    instructions=(
        "행정안전부 지방재정365 OpenAPI를 통해 전국 지방자치단체의 자치단체 코드, "
        "기능별 세출예산, 세부사업별 세출 집행현황, 재정자립도, 채무비율, 세입·세출 결산을 실시간 조회합니다. "
        "지자체 코드가 필요할 때는 먼저 search_local_governments(JEDHI)로 광역(wa_laf_cd)·기초(laf_cd) 코드를 확인한 뒤 "
        "예산·집행 조회 도구를 호출하세요."
    ),
)


def _get_lofin_api_key() -> str:
    raw = os.environ.get("LOFIN_API_KEY", "").strip()
    if not raw:
        raise RuntimeError(
            "환경변수 LOFIN_API_KEY가 설정되어 있지 않습니다. "
            "지방재정365(https://www.lofin365.go.kr) 마이페이지 > 인증키발급에서 무료 인증키를 발급받아 설정하세요."
        )
    return unquote(raw)


def _safe_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(str(val).replace(",", "").strip())
    except ValueError:
        return None


def _parse_lofin_xml(text: str, service_code: str) -> Dict[str, Any]:
    root = ET.fromstring(text.encode("utf-8"))
    code_el = root.find(".//CODE")
    msg_el = root.find(".//MESSAGE")
    result_code = (code_el.text or "").strip() if code_el is not None else ""
    result_msg = (msg_el.text or "").strip() if msg_el is not None else ""

    if result_code == "INFO-200":
        return {"total_count": 0, "result_code": result_code, "result_message": result_msg, "items": []}
    if result_code and result_code != "INFO-000":
        hint = LOFIN_ERROR_GUIDE.get(result_code, "")
        raise RuntimeError(f"지방재정365 API 오류 [{result_code}]: {result_msg} {hint}".strip())

    total_el = root.find(".//list_total_count")
    total_count = int((total_el.text or "0").strip()) if total_el is not None and (total_el.text or "").strip().isdigit() else 0

    rows: List[Dict[str, Any]] = []
    for row_el in root.findall(".//row"):
        row_dict: Dict[str, Any] = {}
        for child in row_el:
            row_dict[child.tag] = (child.text or "").strip()
        if row_dict:
            rows.append(row_dict)

    return {
        "total_count": total_count or len(rows),
        "result_code": result_code or "INFO-000",
        "result_message": result_msg or "정상 처리",
        "items": rows,
        "service_code": service_code,
    }


def _parse_lofin_json(payload: Any, service_code: str) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        return {"total_count": 0, "result_code": "UNKNOWN", "result_message": "", "items": []}

    # 최상위 RESULT 오류/빈결과 처리 (예: {"RESULT": {"CODE": "INFO-200", "MESSAGE": "해당하는 데이터가 없습니다."}})
    if "RESULT" in payload and isinstance(payload["RESULT"], dict):
        res = payload["RESULT"]
        code = str(res.get("CODE", "")).strip()
        msg = str(res.get("MESSAGE", "")).strip()
        if code == "INFO-200":
            return {"total_count": 0, "result_code": code, "result_message": msg, "items": []}
        if code and code != "INFO-000":
            hint = LOFIN_ERROR_GUIDE.get(code, "")
            raise RuntimeError(f"지방재정365 API 오류 [{code}]: {msg} {hint}".strip())

    # 서비스코드 키 탐색 (대소문자 무관)
    body = payload.get(service_code)
    if body is None:
        for k, v in payload.items():
            if k.upper() == service_code.upper() or isinstance(v, list):
                body = v
                break

    total_count = 0
    result_code = "INFO-000"
    result_msg = ""
    rows: List[Dict[str, Any]] = []

    if isinstance(body, list):
        for part in body:
            if not isinstance(part, dict):
                continue
            if "head" in part and isinstance(part["head"], list):
                for h in part["head"]:
                    if not isinstance(h, dict):
                        continue
                    if "list_total_count" in h:
                        try:
                            total_count = int(h["list_total_count"])
                        except (TypeError, ValueError):
                            pass
                    if "RESULT" in h and isinstance(h["RESULT"], dict):
                        result_code = str(h["RESULT"].get("CODE", result_code)).strip()
                        result_msg = str(h["RESULT"].get("MESSAGE", result_msg)).strip()
            if "row" in part:
                raw_rows = part["row"]
                if isinstance(raw_rows, list):
                    rows.extend(r for r in raw_rows if isinstance(r, dict))
                elif isinstance(raw_rows, dict):
                    rows.append(raw_rows)

    if result_code == "INFO-200":
        return {"total_count": 0, "result_code": result_code, "result_message": result_msg, "items": []}
    if result_code and result_code != "INFO-000":
        hint = LOFIN_ERROR_GUIDE.get(result_code, "")
        raise RuntimeError(f"지방재정365 API 오류 [{result_code}]: {result_msg} {hint}".strip())

    return {
        "total_count": total_count or len(rows),
        "result_code": result_code,
        "result_message": result_msg,
        "items": rows,
    }


async def _call_lofin_api(
    service_code: str,
    extra_params: Optional[Dict[str, Any]] = None,
    page: int = 1,
    page_size: int = 100,
) -> Dict[str, Any]:
    api_key = _get_lofin_api_key()
    code = service_code.strip().upper()
    clamped_size = max(1, min(int(page_size), 1000))
    clamped_page = max(1, int(page))

    params: Dict[str, Any] = {
        "Key": api_key,
        "Type": "json",
        "pIndex": clamped_page,
        "pSize": clamped_size,
    }
    if extra_params:
        for k, v in extra_params.items():
            if v is not None and str(v).strip() != "":
                params[k] = str(v).strip()

    last_error: Optional[Exception] = None
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
        for base_url in (LOFIN_PRIMARY_BASE, LOFIN_FALLBACK_BASE):
            url = f"{base_url}/{code}"
            try:
                resp = await client.get(url, params=params)
                if resp.status_code == 404 and base_url == LOFIN_PRIMARY_BASE:
                    continue
                resp.raise_for_status()
                text = resp.text.strip()
                if text.startswith("{") or text.startswith("["):
                    parsed = _parse_lofin_json(resp.json(), code)
                elif text.startswith("<"):
                    parsed = _parse_lofin_xml(text, code)
                else:
                    raise RuntimeError(f"지방재정365 응답 파싱 불가: {text[:200]}")
                parsed["service_code"] = code
                parsed["endpoint"] = base_url
                parsed["page"] = clamped_page
                parsed["page_size"] = clamped_size
                return parsed
            except RuntimeError:
                raise
            except Exception as exc:
                last_error = exc
                if base_url == LOFIN_PRIMARY_BASE:
                    continue
                raise RuntimeError(f"지방재정365 API 호출 실패 ({code}): {exc}") from exc

    raise RuntimeError(f"지방재정365 API 호출 실패 ({code}): {last_error}")


def _row_matches_keyword(row: Dict[str, Any], keyword: str) -> bool:
    kw = keyword.strip().lower()
    if not kw:
        return True
    return any(kw in str(v).lower() for v in row.values() if v is not None)


@mcp.custom_route("/health", methods=["GET"])
async def health_check(_request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "status": "ok",
            "service": "Local Finance MCP",
            "api_key_configured": bool(os.environ.get("LOFIN_API_KEY", "").strip()),
            "timestamp_kst": datetime.now(KST).isoformat(),
        }
    )


@mcp.tool()
async def list_local_finance_services(keyword: str = "") -> Dict[str, Any]:
    """지방재정365 OpenAPI 주요 서비스코드 목록과 파라미터 안내를 검색합니다.

    Args:
        keyword: 검색 키워드 (예: '재정자립도', '세출', '채무', '결산', '집행', 비우면 전체 반환)
    """
    kw = keyword.strip().lower()
    matched = [
        item for item in LOFIN_SERVICE_CATALOG
        if not kw or kw in item["name"].lower() or kw in item["category"].lower()
        or kw in item["description"].lower() or kw in item["code"].lower()
    ]
    return {
        "total_catalog_entries": len(matched),
        "services": matched,
        "note": "목록 외 지방재정365 146종 OpenAPI 서비스코드도 query_lofin_service 도구로 직접 호출할 수 있습니다.",
    }


@mcp.tool()
async def search_local_governments(
    fiscal_year: int = 2025,
    keyword: str = "",
) -> Dict[str, Any]:
    """지방재정365 자치단체 코드 목록(JEDHI)에서 광역(wa_laf_cd)·기초(laf_cd) 코드를 검색합니다.

    Args:
        fiscal_year: 회계연도 (예: 2025, 2026)
        keyword: 지자체명 검색어 (예: '거제', '경남', '통영', 비우면 전체 목록 반환)
    """
    data = await _call_lofin_api(
        "JEDHI",
        extra_params={"fyr": fiscal_year},
        page=1,
        page_size=500,
    )
    items = [r for r in data["items"] if _row_matches_keyword(r, keyword)]
    return {
        "service": "지방재정365 자치단체 코드 목록 (JEDHI)",
        "fiscal_year": fiscal_year,
        "keyword": keyword,
        "matched_count": len(items),
        "total_count": data["total_count"],
        "items": items[:100],
    }


@mcp.tool()
async def get_expenditure_budget_by_function(
    fiscal_year: int = 2025,
    wa_laf_cd: str = "",
    laf_cd: str = "",
    keyword: str = "",
    page: int = 1,
    page_size: int = 100,
) -> Dict[str, Any]:
    """지방재정365 구조별·기능별 세출예산(AIDFA)을 조회합니다.

    Args:
        fiscal_year: 회계연도 (예: 2025, 2026)
        wa_laf_cd: 광역자치단체 코드 (search_local_governments로 확인, 선택)
        laf_cd: 기초자치단체 코드 (search_local_governments로 확인, 선택)
        keyword: 지자체명 또는 분야·부문명 필터 키워드 (예: '거제', '농림해양수산', '문화', '사회복지')
        page: 페이지 번호 (기본값 1)
        page_size: 페이지당 건수 (기본값 100, 최대 1000)
    """
    extra: Dict[str, Any] = {"fyr": fiscal_year}
    if wa_laf_cd.strip():
        extra["wa_laf_cd"] = wa_laf_cd.strip()
    if laf_cd.strip():
        extra["laf_cd"] = laf_cd.strip()

    data = await _call_lofin_api("AIDFA", extra_params=extra, page=page, page_size=page_size)
    items = [r for r in data["items"] if _row_matches_keyword(r, keyword)]
    return {
        "service": "지방재정365 구조별·기능별 세출예산 (AIDFA)",
        "fiscal_year": fiscal_year,
        "wa_laf_cd": wa_laf_cd or None,
        "laf_cd": laf_cd or None,
        "keyword": keyword or None,
        "matched_count": len(items),
        "total_count": data["total_count"],
        "page": data["page"],
        "items": items,
    }


@mcp.tool()
async def get_detailed_project_execution(
    fiscal_year: int = 2025,
    exe_ymd: str = "",
    wa_laf_cd: str = "",
    laf_cd: str = "",
    project_keyword: str = "",
    account_keyword: str = "",
    page: int = 1,
    page_size: int = 200,
) -> Dict[str, Any]:
    """지방재정365 세부사업별 세출현황 및 집행률(QWGJK)을 조회합니다.

    Args:
        fiscal_year: 회계연도 (예: 2025, 2026)
        exe_ymd: 집행 기준일자 YYYYMMDD (비우면 해당 연도 12월 31일 또는 오늘 기준 자동 설정)
        wa_laf_cd: 광역자치단체 코드 (선택)
        laf_cd: 기초자치단체 코드 (예: 거제시 코드 — search_local_governments로 사전 조회 권장)
        project_keyword: 세부사업명·부서명·단체명 검색어 (예: '고향사랑', '주민자치', '어촌', '해양')
        account_keyword: 회계명 검색어 (예: '고향사랑기금', '일반회계', '특별회계')
        page: 페이지 번호 (기본값 1)
        page_size: 페이지당 건수 (기본값 200, 최대 1000)
    """
    now_kst = datetime.now(KST)
    if not exe_ymd.strip():
        if fiscal_year < now_kst.year:
            resolved_ymd = f"{fiscal_year}1231"
        else:
            resolved_ymd = (now_kst - timedelta(days=2)).strftime("%Y%m%d")
    else:
        resolved_ymd = exe_ymd.strip().replace("-", "")

    extra: Dict[str, Any] = {"fyr": fiscal_year, "exe_ymd": resolved_ymd}
    if wa_laf_cd.strip():
        extra["wa_laf_cd"] = wa_laf_cd.strip()
    if laf_cd.strip():
        extra["laf_cd"] = laf_cd.strip()

    data = await _call_lofin_api("QWGJK", extra_params=extra, page=page, page_size=page_size)
    filtered: List[Dict[str, Any]] = []
    for row in data["items"]:
        if project_keyword.strip() and not _row_matches_keyword(row, project_keyword):
            continue
        if account_keyword.strip():
            acnt_text = " ".join(
                str(row.get(k, "")) for k in ("acnt_dv_nm", "acnt_nm", "acct_nm")
            ).lower()
            if account_keyword.strip().lower() not in acnt_text and not _row_matches_keyword(row, account_keyword):
                continue

        # 예산현액·집행액이 있으면 집행률(%) 자동 보강
        enriched = dict(row)
        budget = _safe_float(row.get("bdg_cash_amt") or row.get("ep_amt") or row.get("bdg_amt"))
        executed = _safe_float(row.get("ep_amt") if "bdg_cash_amt" in row else row.get("exe_amt"))
        if budget and budget > 0 and executed is not None:
            enriched["computed_execution_rate_pct"] = round((executed / budget) * 100, 2)
        filtered.append(enriched)

    return {
        "service": "지방재정365 세부사업별 세출현황·집행 (QWGJK)",
        "fiscal_year": fiscal_year,
        "exe_ymd": resolved_ymd,
        "wa_laf_cd": wa_laf_cd or None,
        "laf_cd": laf_cd or None,
        "matched_count": len(filtered),
        "total_count": data["total_count"],
        "page": data["page"],
        "items": filtered,
    }


@mcp.tool()
async def get_fiscal_indicators(
    fiscal_year: int = 2024,
    indicator: str = "fiscal_independence",
    local_gov_keyword: str = "",
    page: int = 1,
    page_size: int = 300,
) -> Dict[str, Any]:
    """지방재정365 핵심 재정지표 및 결산 통계를 조회합니다.

    Args:
        fiscal_year: 회계연도 (예: 2023, 2024, 2025)
        indicator: 조회 지표 종류
            - 'fiscal_independence': 재정자립도(최종, JFIED)
            - 'debt_ratio': 예산대비 채무비율 (HEDFC)
            - 'expenditure_settlement_account': 회계별 단체별 세출결산 (CDDFA)
            - 'expenditure_settlement_function': 구조별·기능별 세출결산 (GGNSE)
            - 'revenue_settlement': 재원별 회계별 세입결산 (FIACRV)
        local_gov_keyword: 지자체명 필터 (예: '거제', '경남', 비우면 전체 반환)
        page: 페이지 번호 (기본값 1)
        page_size: 페이지당 건수 (기본값 300, 최대 1000)
    """
    service_code = INDICATOR_CODE_MAP.get(indicator.strip().lower(), indicator.strip().upper())

    # 신규 API(fyr) 우선 호출 후 데이터 없으면 구 파라미터(accnut_year) 자동 재시도
    data = await _call_lofin_api(
        service_code,
        extra_params={"fyr": fiscal_year},
        page=page,
        page_size=page_size,
    )
    if not data["items"]:
        fallback_data = await _call_lofin_api(
            service_code,
            extra_params={"accnut_year": fiscal_year},
            page=page,
            page_size=page_size,
        )
        if fallback_data["items"]:
            data = fallback_data

    items = [r for r in data["items"] if _row_matches_keyword(r, local_gov_keyword)]
    return {
        "service": f"지방재정365 재정지표·결산 ({service_code})",
        "indicator": indicator,
        "service_code": service_code,
        "fiscal_year": fiscal_year,
        "local_gov_keyword": local_gov_keyword or None,
        "matched_count": len(items),
        "total_count": data["total_count"],
        "page": data["page"],
        "items": items,
    }


@mcp.tool()
async def query_lofin_service(
    service_code: str,
    params: Optional[Dict[str, Any]] = None,
    keyword: str = "",
    page: int = 1,
    page_size: int = 100,
) -> Dict[str, Any]:
    """지방재정365 OpenAPI 146종 중 임의의 서비스코드를 직접 호출합니다.

    Args:
        service_code: 지방재정365 서비스코드 (예: 'JEDHI', 'AIDFA', 'QWGJK', 'JFIED', 'GGNSE' 등)
        params: 추가 쿼리 파라미터 딕셔너리 (예: {'fyr': 2025, 'wa_laf_cd': '4800000'})
        keyword: 반환 행 필터링용 선택 키워드 (예: '거제')
        page: 페이지 번호 (기본값 1)
        page_size: 페이지당 건수 (기본값 100, 최대 1000)
    """
    data = await _call_lofin_api(
        service_code=service_code,
        extra_params=params,
        page=page,
        page_size=page_size,
    )
    items = [r for r in data["items"] if _row_matches_keyword(r, keyword)]
    return {
        "service": f"지방재정365 OpenAPI ({data['service_code']})",
        "service_code": data["service_code"],
        "endpoint": data["endpoint"],
        "params": params or {},
        "matched_count": len(items),
        "total_count": data["total_count"],
        "page": data["page"],
        "items": items,
    }


def _wrap_bearer_auth(asgi_app: Any) -> Any:
    """MCP_AUTH_TOKEN 환경변수가 설정된 경우 Bearer 토큰 인증 적용."""
    token = os.environ.get("MCP_AUTH_TOKEN", "").strip()
    if not token:
        return asgi_app

    async def middleware(scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http" and scope.get("path") != "/health":
            headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers", [])}
            if headers.get("authorization", "") != f"Bearer {token}":
                response = JSONResponse({"error": "Unauthorized"}, status_code=401)
                await response(scope, receive, send)
                return
        await asgi_app(scope, receive, send)

    return middleware


app = _wrap_bearer_auth(mcp.http_app(path="/mcp"))


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(app, host=host, port=port)
