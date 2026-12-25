
import json
import os
import re
import time
import threading
from datetime import datetime, timezone
from urllib.parse import urlparse, parse_qs, quote
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

try:
    import psycopg
    DATABASE_DRIVER_AVAILABLE = True
except ImportError:
    psycopg = None
    DATABASE_DRIVER_AVAILABLE = False


# ============================================================
# COINSENTRA AI BUYER PRO 6.2
# Multi-chain crypto discovery and buyer research
# Neon database integration
# ============================================================

HOST = "0.0.0.0"
PORT = int(os.environ.get("PORT", "8080"))

GECKO = "https://api.geckoterminal.com/api/v2"
GOPLUS = "https://api.gopluslabs.io/api/v1"
RUGCHECK = "https://api.rugcheck.xyz/v1"

REQUEST_TIMEOUT = 15
REFRESH_SECONDS = 90
MAX_RETRY_SECONDS = 600
MAX_POOLS_PER_CHAIN = 20

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
DATABASE_ENABLED = bool(DATABASE_URL and DATABASE_DRIVER_AVAILABLE)

NETWORKS = {
    "solana": {
        "name": "Solana",
        "gecko": "solana",
        "chain_id": None,
        "explorer": "https://solscan.io/token/"
    },
    "ethereum": {
        "name": "Ethereum",
        "gecko": "eth",
        "chain_id": "1",
        "explorer": "https://etherscan.io/token/"
    },
    "bnb": {
        "name": "BNB Chain",
        "gecko": "bsc",
        "chain_id": "56",
        "explorer": "https://bscscan.com/token/"
    },
    "base": {
        "name": "Base",
        "gecko": "base",
        "chain_id": "8453",
        "explorer": "https://basescan.org/token/"
    }
}

cache_lock = threading.Lock()
cached_pools = []
last_success = None
last_errors = {}

analysis_cache = {}
analysis_lock = threading.Lock()

database_lock = threading.Lock()
database_status = {
    "configured": DATABASE_ENABLED,
    "connected": False,
    "last_error": None,
    "last_check": None
}


# ============================================================
# GENERAL HELPERS
# ============================================================

def safe_number(value):
    try:
        result = float(value)

        if result != result or result in (
            float("inf"), float("-inf")
        ):
            return 0.0

        return result

    except (TypeError, ValueError):
        return 0.0


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def get_age_seconds(created_at):
    if not created_at:
        return 999999999

    try:
        created = datetime.fromisoformat(
            str(created_at).replace("Z", "+00:00")
        )

        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)

        return max(
            0,
            int(
                (
                    datetime.now(timezone.utc) - created
                ).total_seconds()
            )
        )

    except (ValueError, TypeError):
        return 999999999


def age_text(seconds):
    if seconds >= 999999999:
        return "Unknown"

    if seconds < 60:
        return str(seconds) + " sec"

    if seconds < 3600:
        return str(seconds // 60) + " min"

    if seconds < 86400:
        return str(seconds // 3600) + " hr"

    return str(seconds // 86400) + " days"


def api_get(url, extra_headers=None):
    headers = {
        "Accept": "application/json",
        "User-Agent": "CoinSentraAI/6.2 BuyerResearch"
    }

    if extra_headers:
        headers.update(extra_headers)

    request = Request(url, headers=headers)

    with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def clamp(value, minimum=0, maximum=100):
    return max(
        minimum,
        min(maximum, int(round(value)))
    )


def risk_level_from_score(score):
    if score is None:
        return "unknown"

    score = clamp(score)

    if score >= 85:
        return "critical"

    if score >= 60:
        return "high"

    if score >= 30:
        return "medium"

    return "low"


# ============================================================
# NEON DATABASE
# ============================================================

def database_connect():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured.")

    if not DATABASE_DRIVER_AVAILABLE:
        raise RuntimeError(
            "psycopg is not installed. Add psycopg[binary] to requirements.txt."
        )

    return psycopg.connect(
        DATABASE_URL,
        connect_timeout=5
    )


def database_health_check():
    global database_status

    if not DATABASE_URL:
        with database_lock:
            database_status.update({
                "configured": False,
                "connected": False,
                "last_error": "DATABASE_URL is not configured.",
                "last_check": utc_now()
            })

        return False

    if not DATABASE_DRIVER_AVAILABLE:
        with database_lock:
            database_status.update({
                "configured": True,
                "connected": False,
                "last_error": "psycopg is not installed.",
                "last_check": utc_now()
            })

        return False

    try:
        with database_connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()

        with database_lock:
            database_status.update({
                "configured": True,
                "connected": True,
                "last_error": None,
                "last_check": utc_now()
            })

        return True

    except Exception as error:
        with database_lock:
            database_status.update({
                "configured": True,
                "connected": False,
                "last_error": str(error)[:250],
                "last_check": utc_now()
            })

        print("Database connection error:", str(error)[:250])
        return False


def save_token_scan(report):
    """
    Save a completed token research report.
    user_id remains NULL until authentication is implemented.
    """

    if not DATABASE_ENABLED:
        return False

    try:
        network = report.get("network")

        if network not in NETWORKS:
            return False

        security = report.get("security") or {}
        opportunity = report.get("opportunityScore")
        risk = security.get("riskScore")

        level = (
            "unknown"
            if risk is None
            else risk_level_from_score(risk)
        )

        analysis_json = json.dumps(
            report,
            ensure_ascii=False
        )

        with database_connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO public.token_scans (
                        user_id,
                        chain,
                        token_address,
                        opportunity_score,
                        risk_score,
                        risk_level,
                        analysis
                    )
                    VALUES (
                        NULL, %s, %s, %s, %s, %s, %s::jsonb
                    )
                    """,
                    (
                        network,
                        report.get("tokenAddress"),
                        opportunity,
                        risk,
                        level,
                        analysis_json
                    )
                )

        print(
            "Database: token scan saved:",
            network,
            report.get("tokenAddress")
        )

        return True

    except Exception as error:
        print("Database token scan error:", str(error)[:250])
        return False


def save_security_report(network, address, security):
    """Save contract security results separately."""

    if not DATABASE_ENABLED:
        return False

    try:
        if network not in NETWORKS:
            return False

        risk = security.get("riskScore")

        level = (
            "unknown"
            if risk is None
            else risk_level_from_score(risk)
        )

        findings = {
            "warnings": security.get("warnings", []),
            "checks": security.get("checks", []),
            "buyTax": security.get("buyTax"),
            "sellTax": security.get("sellTax"),
            "rugcheckScore": security.get("rugcheckScore"),
            "source": security.get("source"),
            "provider": security.get("provider")
        }

        findings_json = json.dumps(
            findings,
            ensure_ascii=False
        )

        with database_connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO public.security_reports (
                        chain,
                        token_address,
                        provider,
                        risk_score,
                        risk_level,
                        findings
                    )
                    VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                    """,
                    (
                        network,
                        address,
                        security.get("provider"),
                        risk,
                        level,
                        findings_json
                    )
                )

        print(
            "Database: security report saved:",
            network,
            address
        )

        return True

    except Exception as error:
        print("Database security report error:", str(error)[:250])
        return False


# ============================================================
# OPPORTUNITY SCORING
# Market-data heuristic, NOT a buy signal.
# ============================================================

def calculate_scores(liquidity, volume, age_seconds):
    score = 0
    risk = 0

    if liquidity >= 50000:
        score += 30
    elif liquidity >= 20000:
        score += 25
    elif liquidity >= 10000:
        score += 20
    elif liquidity >= 5000:
        score += 15
    elif liquidity >= 1000:
        score += 8
    else:
        risk += 35

    if volume >= 100000:
        score += 25
    elif volume >= 25000:
        score += 20
    elif volume >= 5000:
        score += 15
    elif volume >= 1000:
        score += 8

    if age_seconds <= 300:
        score += 20
        risk += 25
    elif age_seconds <= 1800:
        score += 18
        risk += 15
    elif age_seconds <= 7200:
        score += 12
        risk += 8
    elif age_seconds <= 86400:
        score += 8
    else:
        score += 4

    if liquidity > 0 and volume > liquidity * 10:
        risk += 15

    return clamp(score), clamp(risk)


# ============================================================
# GECKOTERMINAL DATA
# ============================================================

def parse_pool(pool, included, network_key):
    attributes = pool.get("attributes", {})
    relationships = pool.get("relationships", {})

    token_map = {}

    for item in included:
        if item.get("type") == "token":
            token_map[item.get("id", "")] = item.get(
                "attributes", {}
            )

    base_data = (
        relationships.get("base_token", {}).get("data") or {}
    )

    base_id = base_data.get("id", "")
    token = token_map.get(base_id, {})

    pool_address = attributes.get("address", "")
    token_address = token.get("address", "")

    pool_name = attributes.get("name", "Unknown Pool")

    token_name = (
        token.get("name")
        or pool_name.split(" / ")[0].strip()
    )

    token_symbol = (
        token.get("symbol")
        or token_name[:12]
    )

    liquidity = safe_number(
        attributes.get("reserve_in_usd")
    )

    volume_data = attributes.get("volume_usd", {})

    if not isinstance(volume_data, dict):
        volume_data = {}

    volume = safe_number(volume_data.get("h24"))

    price = safe_number(
        attributes.get("base_token_price_usd")
    )

    market_cap = safe_number(
        attributes.get("market_cap_usd")
    )

    if market_cap <= 0:
        market_cap = safe_number(
            attributes.get("fdv_usd")
        )

    age_seconds = get_age_seconds(
        attributes.get("pool_created_at")
    )

    score, risk = calculate_scores(
        liquidity,
        volume,
        age_seconds
    )

    network = NETWORKS[network_key]

    return {
        "network": network_key,
        "networkName": network["name"],
        "name": str(token_name)[:100],
        "symbol": str(token_symbol)[:30],
        "address": str(pool_address),
        "tokenAddress": str(token_address),
        "price": price,
        "liquidity": liquidity,
        "volume": volume,
        "marketCap": market_cap,
        "ageSeconds": age_seconds,
        "age": age_text(age_seconds),
        "score": score,
        "riskScore": risk,
        "securityStatus": "NOT CHECKED",
        "securityRisk": None,
        "securityWarnings": [],
        "explorer": (
            network["explorer"]
            + quote(str(token_address), safe="")
        ),
        "dex": (
            "https://dexscreener.com/"
            + network["gecko"]
            + "/"
            + quote(str(pool_address), safe="")
        )
    }


def fetch_network_pools(network_key):
    network = NETWORKS[network_key]

    url = (
        GECKO
        + "/networks/"
        + network["gecko"]
        + "/new_pools?include=base_token,quote_token"
    )

    payload = api_get(url)

    data = payload.get("data", [])
    included = payload.get("included", [])

    results = []

    for pool in data[:MAX_POOLS_PER_CHAIN]:
        try:
            item = parse_pool(
                pool,
                included,
                network_key
            )

            if item["tokenAddress"] and item["address"]:
                results.append(item)

        except Exception as error:
            print("Pool parsing error:", error)

    return results


def market_data_worker():
    global cached_pools, last_success, last_errors

    retry_seconds = REFRESH_SECONDS

    while True:
        errors = {}
        all_pools = []

        for network_key in NETWORKS:
            try:
                results = fetch_network_pools(network_key)
                all_pools.extend(results)

                print(
                    network_key,
                    "updated:",
                    len(results),
                    "pools"
                )

            except Exception as error:
                message = str(error)[:250]
                errors[network_key] = message

                print(
                    network_key,
                    "data error:",
                    message
                )

        with cache_lock:
            if all_pools:
                cached_pools = all_pools
                last_success = utc_now()

            last_errors = errors

        if all_pools:
            retry_seconds = REFRESH_SECONDS
            time.sleep(REFRESH_SECONDS)
        else:
            retry_seconds = min(
                MAX_RETRY_SECONDS,
                max(60, retry_seconds * 2)
            )

            time.sleep(retry_seconds)


# ============================================================
# TOKEN SEARCH
# ============================================================

def search_tokens(query, network_key):
    if network_key not in NETWORKS:
        raise ValueError("Unsupported network.")

    query = query.strip()[:100]

    if len(query) < 2:
        raise ValueError("Enter at least two characters.")

    network = NETWORKS[network_key]

    url = (
        GECKO
        + "/search/pools?query="
        + quote(query, safe="")
    )

    payload = api_get(url)

    included = payload.get("included", [])
    data = payload.get("data", [])

    results = []

    for pool in data:
        try:
            item = parse_pool(
                pool,
                included,
                network_key
            )

            pool_id = str(
                pool.get("id", "")
            ).lower()

            expected = network["gecko"].lower()

            if not pool_id.startswith(expected + "_"):
                continue

            if item["tokenAddress"]:
                results.append(item)

        except Exception:
            continue

    results.sort(
        key=lambda item: item["liquidity"],
        reverse=True
    )

    return results[:15]


# ============================================================
# GOPLUS EVM SECURITY ANALYSIS
# ============================================================

def analyze_evm_security(network_key, token_address):
    network = NETWORKS[network_key]
    chain_id = network["chain_id"]

    url = (
        GOPLUS
        + "/token_security/"
        + chain_id
        + "?contract_addresses="
        + quote(token_address, safe="")
    )

    payload = api_get(url)
    result = payload.get("result", {})

    if not isinstance(result, dict):
        raise ValueError("Unexpected GoPlus response.")

    token_data = result.get(token_address.lower())

    if not token_data:
        token_data = result.get(token_address)

    if not isinstance(token_data, dict):
        raise ValueError("Security information not returned.")

    warnings = []
    risk = 0
    checks = []

    def flag(name, description, points):
        nonlocal risk

        value = str(
            token_data.get(name, "")
        ).lower()

        if value in ("1", "true", "yes"):
            warnings.append(description)
            risk += points

            checks.append({
                "name": description,
                "status": "WARNING"
            })

        elif value in ("0", "false", "no"):
            checks.append({
                "name": description,
                "status": "PASSED"
            })

        else:
            checks.append({
                "name": description,
                "status": "UNKNOWN"
            })

    flag("is_honeypot", "Honeypot detected", 60)
    flag("cannot_buy", "Buying restricted", 50)
    flag("cannot_sell_all", "Selling restrictions detected", 40)
    flag("is_mintable", "Token can be minted", 20)
    flag("hidden_owner", "Hidden owner detected", 30)
    flag("can_take_back_ownership", "Ownership can be reclaimed", 30)
    flag("owner_change_balance", "Owner can change balances", 45)
    flag("transfer_pausable", "Transfers can be paused", 20)
    flag("is_blacklisted", "Blacklist function detected", 20)

    # GoPlus polarity:
    # 1 = source verified/open
    # 0 = source not verified

    open_source = str(
        token_data.get("is_open_source", "")
    ).lower()

    if open_source in ("1", "true", "yes"):
        checks.append({
            "name": "Contract source verified",
            "status": "PASSED"
        })

    elif open_source in ("0", "false", "no"):
        warnings.append("Contract source is not verified")
        risk += 15

        checks.append({
            "name": "Contract source verified",
            "status": "WARNING"
        })

    else:
        checks.append({
            "name": "Contract source verified",
            "status": "UNKNOWN"
        })

    # A proxy is a feature requiring review, not proof of fraud.
    flag("is_proxy", "Proxy contract detected - review required", 5)

    buy_tax = safe_number(token_data.get("buy_tax"))
    sell_tax = safe_number(token_data.get("sell_tax"))

    if buy_tax > 10:
        warnings.append("High buy tax: " + str(buy_tax) + "%")
        risk += 20

    if sell_tax > 10:
        warnings.append("High sell tax: " + str(sell_tax) + "%")
        risk += 25

    if buy_tax > 50 or sell_tax > 50:
        risk += 20
        warnings.append("Extremely high transaction tax")

    risk = clamp(risk)

    if risk >= 60:
        level = "HIGH RISK"
    elif risk >= 30:
        level = "CAUTION"
    else:
        level = "LOW DETECTED RISK"

    return {
        "available": True,
        "provider": "GoPlus",
        "riskScore": risk,
        "level": level,
        "warnings": warnings,
        "checks": checks,
        "buyTax": buy_tax,
        "sellTax": sell_tax,
        "source": "GoPlus Token Security API"
    }


# ============================================================
# RUGCHECK SOLANA SECURITY ANALYSIS
# ============================================================

def analyze_solana_security(token_address):
    url = (
        RUGCHECK
        + "/tokens/"
        + quote(token_address, safe="")
        + "/report"
    )

    payload = api_get(url)

    if not isinstance(payload, dict):
        raise ValueError("Unexpected RugCheck response.")

    warnings = []
    checks = []
    risk = 0

    token_data = payload.get("token", {})

    if not isinstance(token_data, dict):
        token_data = {}

    mint_authority = token_data.get("mintAuthority")
    freeze_authority = token_data.get("freezeAuthority")

    if mint_authority:
        warnings.append("Mint authority is still enabled")
        checks.append({
            "name": "Mint authority",
            "status": "WARNING"
        })
        risk += 25
    else:
        checks.append({
            "name": "Mint authority",
            "status": "PASSED"
        })

    if freeze_authority:
        warnings.append("Freeze authority is still enabled")
        checks.append({
            "name": "Freeze authority",
            "status": "WARNING"
        })
        risk += 25
    else:
        checks.append({
            "name": "Freeze authority",
            "status": "PASSED"
        })

    risks = payload.get("risks", [])

    for item in risks:
        if not isinstance(item, dict):
            continue

        description = str(
            item.get("description")
            or item.get("name")
            or "Detected risk"
        )[:200]

        level = str(
            item.get("level", "")
        ).lower()

        warnings.append(description)

        if level in ("danger", "critical", "high"):
            risk += 20
        elif level in ("warn", "warning", "medium"):
            risk += 10
        else:
            risk += 5

    rugcheck_score = payload.get("score_normalised")

    if rugcheck_score is None:
        rugcheck_score = payload.get("score_normalized")

    # Provider score is informational only.
    # It is not mixed into our own risk score.

    risk = clamp(risk)

    if risk >= 60:
        level = "HIGH RISK"
    elif risk >= 30:
        level = "CAUTION"
    else:
        level = "LOW DETECTED RISK"

    return {
        "available": True,
        "provider": "RugCheck",
        "riskScore": risk,
        "level": level,
        "warnings": warnings[:30],
        "checks": checks,
        "rugcheckScore": rugcheck_score,
        "source": "RugCheck Solana Token Report",
        "scoreNote": (
            "RugCheck provider score is displayed separately "
            "and is not mixed into the CoinSentraAI risk score."
        )
    }


# ============================================================
# COMPLETE TOKEN ANALYSIS
# ============================================================

def perform_analysis(network_key, token_address):
    if network_key not in NETWORKS:
        raise ValueError("Unsupported network.")

    token_address = token_address.strip()

    if not token_address or len(token_address) > 100:
        raise ValueError("Invalid token address.")

    if not re.fullmatch(r"[A-Za-z0-9]{20,100}", token_address):
        raise ValueError("Invalid token address format.")

    cache_key = network_key + ":" + token_address.lower()

    with analysis_lock:
        cached = analysis_cache.get(cache_key)

        if cached and time.time() - cached["time"] < 300:
            return cached["data"]

    if network_key == "solana":
        security = analyze_solana_security(token_address)
    else:
        security = analyze_evm_security(network_key, token_address)

    with cache_lock:
        matching = [
            p for p in cached_pools
            if (
                p["network"] == network_key
                and p["tokenAddress"].lower() == token_address.lower()
            )
        ]

    if matching:
        market = max(matching, key=lambda p: p["liquidity"])
    else:
        market = None

    opportunity = market["score"] if market else None
    market_risk = market["riskScore"] if market else None
    security_risk = security.get("riskScore")

    if security_risk is None:
        assessment = "SECURITY DATA UNAVAILABLE"
    elif security_risk >= 60:
        assessment = "HIGH RISK"
    elif security_risk >= 30:
        assessment = "CAUTION"
    elif market and market["liquidity"] < 1000:
        assessment = "LOW LIQUIDITY"
    else:
        assessment = "NO MAJOR FLAGS DETECTED"

    report = {
        "ok": True,
        "network": network_key,
        "networkName": NETWORKS[network_key]["name"],
        "tokenAddress": token_address,
        "assessment": assessment,
        "security": security,
        "opportunityScore": opportunity,
        "marketRiskScore": market_risk,
        "market": market,
        "generated": utc_now(),
        "limitations": [
            "This is automated screening, not a complete security audit.",
            "A low detected risk does not prove a token is safe.",
            "Security providers may have incomplete or delayed information.",
            "Opportunity scores are not price predictions or buy recommendations.",
            "Security risk score is based on detected flags, not a guarantee."
        ]
    }

    # Database failures do not interrupt the research response.
    save_security_report(network_key, token_address, security)
    save_token_scan(report)

    with analysis_lock:
        analysis_cache[cache_key] = {
            "time": time.time(),
            "data": report
        }

    return report
