
import os
import json
import time
import re
import threading
from datetime import datetime, timezone
from urllib.parse import quote, urlparse, parse_qs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen
from urllib.error import HTTPError

# ==========================================================
# COINSENTRA AI BUYER BETA 6.1
# SOLANA + ETHEREUM + BNB + BASE
# ==========================================================

HOST = "0.0.0.0"
PORT = int(os.environ.get("PORT", "8080"))

GECKO = "https://api.geckoterminal.com/api/v2"
GOPLUS = "https://api.gopluslabs.io/api/v1"
RUGCHECK = "https://api.rugcheck.xyz/v1"

REFRESH_SECONDS = 90
REQUEST_TIMEOUT = 15
MAX_POOLS = 20

NETWORKS = {
    "solana": {
        "name": "Solana",
        "gecko": "solana",
        "explorer": "https://solscan.io/token/"
    },
    "ethereum": {
        "name": "Ethereum",
        "gecko": "eth",
        "chain": "1",
        "explorer": "https://etherscan.io/token/"
    },
    "bnb": {
        "name": "BNB Chain",
        "gecko": "bsc",
        "chain": "56",
        "explorer": "https://bscscan.com/token/"
    },
    "base": {
        "name": "Base",
        "gecko": "base",
        "chain": "8453",
        "explorer": "https://basescan.org/token/"
    }
}

lock = threading.Lock()
pools_cache = []
last_update = None
network_errors = {}
analysis_cache = {}
analysis_lock = threading.Lock()


# ==========================================================
# HELPERS
# ==========================================================

def number(value):
    try:
        n = float(value)
        if n != n or abs(n) == float("inf"):
            return 0.0
        return n
    except (TypeError, ValueError):
        return 0.0


def clamp(value):
    return max(0, min(100, int(round(value))))


def now():
    return datetime.now(timezone.utc).isoformat()


def age_seconds(created):
    if not created:
        return 999999999
    try:
        d = datetime.fromisoformat(
            str(created).replace("Z", "+00:00")
        )
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return max(
            0,
            int((datetime.now(timezone.utc) - d).total_seconds())
        )
    except Exception:
        return 999999999


def age_label(seconds):
    if seconds >= 999999999:
        return "Unknown"
    if seconds < 60:
        return str(seconds) + " sec"
    if seconds < 3600:
        return str(seconds // 60) + " min"
    if seconds < 86400:
        return str(seconds // 3600) + " hr"
    return str(seconds // 86400) + " days"


def api_get(url):
    request = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "CoinSentraAI/6.1"
        }
    )
    with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


# ==========================================================
# MARKET SCORING
# ==========================================================

def market_score(liquidity, volume, age):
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

    if age <= 300:
        score += 20
        risk += 25
    elif age <= 1800:
        score += 18
        risk += 15
    elif age <= 7200:
        score += 12
        risk += 8
    elif age <= 86400:
        score += 8
    else:
        score += 4

    if liquidity > 0 and volume > liquidity * 10:
        risk += 15

    return clamp(score), clamp(risk)


# ==========================================================
# GECKOTERMINAL POOL PARSING
# ==========================================================

def parse_pool(pool, included, network_key):
    attrs = pool.get("attributes", {})
    relationships = pool.get("relationships", {})

    token_map = {}
    for item in included:
        if item.get("type") == "token":
            token_map[item.get("id", "")] = item.get("attributes", {})

    base = relationships.get("base_token", {}).get("data") or {}
    token = token_map.get(base.get("id", ""), {})

    pool_address = attrs.get("address", "")
    token_address = token.get("address", "")

    pool_name = attrs.get("name", "Unknown")
    name = token.get("name") or pool_name.split(" / ")[0]
    symbol = token.get("symbol") or name[:12]

    liquidity = number(attrs.get("reserve_in_usd"))

    volume_data = attrs.get("volume_usd", {})
    if not isinstance(volume_data, dict):
        volume_data = {}

    volume = number(volume_data.get("h24"))
    price = number(attrs.get("base_token_price_usd"))

    market_cap = number(attrs.get("market_cap_usd"))
    if market_cap <= 0:
        market_cap = number(attrs.get("fdv_usd"))

    age = age_seconds(attrs.get("pool_created_at"))
    score, risk = market_score(liquidity, volume, age)

    network = NETWORKS[network_key]

    return {
        "network": network_key,
        "networkName": network["name"],
        "name": str(name)[:100],
        "symbol": str(symbol)[:30],
        "address": str(pool_address),
        "tokenAddress": str(token_address),
        "price": price,
        "liquidity": liquidity,
        "volume": volume,
        "marketCap": market_cap,
        "ageSeconds": age,
        "age": age_label(age),
        "score": score,
        "riskScore": risk,
        "explorer": network["explorer"] + quote(str(token_address), safe=""),
        "dex": "https://dexscreener.com/" +
               network["gecko"] + "/" + quote(str(pool_address), safe="")
    }


# ==========================================================
# FOUR NETWORK SCANNER
# ==========================================================

def fetch_network(network_key):
    network = NETWORKS[network_key]

    url = (
        GECKO + "/networks/" +
        network["gecko"] +
        "/new_pools?include=base_token,quote_token"
    )

    payload = api_get(url)
    data = payload.get("data", [])
    included = payload.get("included", [])

    results = []

    for pool in data[:MAX_POOLS]:
        try:
            item = parse_pool(pool, included, network_key)
            if item["address"] and item["tokenAddress"]:
                results.append(item)
        except Exception as error:
            print("Pool parsing error:", error)

    return results


def market_worker():
    global pools_cache, last_update, network_errors

    while True:
        combined = []
        errors = {}

        for network_key in NETWORKS:
            try:
                result = fetch_network(network_key)
                combined.extend(result)
                print(
                    network_key,
                    "pools:",
                    len(result)
                )
            except Exception as error:
                errors[network_key] = str(error)[:200]
                print(network_key, "error:", error)

        with lock:
            if combined:
                pools_cache = combined
                last_update = now()
            network_errors = errors

        time.sleep(REFRESH_SECONDS)


# ==========================================================
# TOKEN SEARCH
# ==========================================================

def search_tokens(query, network_key):
    if network_key not in NETWORKS:
        raise ValueError("Invalid network.")

    query = query.strip()[:100]

    if len(query) < 2:
        raise ValueError("Enter at least two characters.")

    network = NETWORKS[network_key]

    url = (
        GECKO + "/search/pools?query=" +
        quote(query, safe="")
    )

    payload = api_get(url)
    data = payload.get("data", [])
    included = payload.get("included", [])

    results = []

    for pool in data:
        pool_id = str(pool.get("id", "")).lower()

        if not pool_id.startswith(network["gecko"].lower() + "_"):
            continue

        try:
            item = parse_pool(pool, included, network_key)
            if item["tokenAddress"]:
                results.append(item)
        except Exception:
            continue

    results.sort(
        key=lambda x: x["liquidity"],
        reverse=True
    )

    return results[:15]


# ==========================================================
# SECURITY RESEARCH
# ==========================================================

def evm_security(network_key, address):
    network = NETWORKS[network_key]

    url = (
        GOPLUS + "/token_security/" +
        network["chain"] +
        "?contract_addresses=" +
        quote(address, safe="")
    )

    payload = api_get(url)
    result = payload.get("result", {})

    if not isinstance(result, dict):
        raise ValueError("Invalid GoPlus response.")

    token = result.get(address.lower())
    if not token:
        token = result.get(address)

    if not isinstance(token, dict):
        raise ValueError("Security report not found.")

    warnings = []
    checks = []
    risk = 0

    flags = [
        ("is_honeypot", "Honeypot detected", 60),
        ("cannot_buy", "Buying restricted", 50),
        ("cannot_sell_all", "Selling restrictions", 40),
        ("is_mintable", "Minting enabled", 20),
        ("hidden_owner", "Hidden owner", 30),
        ("can_take_back_ownership", "Ownership can be reclaimed", 30),
        ("owner_change_balance", "Owner can change balances", 45),
        ("transfer_pausable", "Transfers can be paused", 20),
        ("is_blacklisted", "Blacklist function", 20),
        ("is_open_source", "Contract source not verified", 15),
        ("is_proxy", "Proxy contract", 5)
    ]

    for key, description, points in flags:
        value = str(token.get(key, "")).lower()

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

    buy_tax = number(token.get("buy_tax"))
    sell_tax = number(token.get("sell_tax"))

    if buy_tax > 10:
        risk += 20
        warnings.append("High buy tax: " + str(buy_tax) + "%")

    if sell_tax > 10:
        risk += 25
        warnings.append("High sell tax: " + str(sell_tax) + "%")

    risk = clamp(risk)

    return {
        "available": True,
        "provider": "GoPlus",
        "riskScore": risk,
        "warnings": warnings,
        "checks": checks,
        "buyTax": buy_tax,
        "sellTax": sell_tax
    }


def solana_security(address):
    url = RUGCHECK + "/tokens/" + quote(address, safe="") + "/report"

    payload = api_get(url)

    if not isinstance(payload, dict):
        raise ValueError("Invalid RugCheck response.")

    token = payload.get("token", {})
    if not isinstance(token, dict):
        token = {}

    warnings = []
    checks = []
    risk = 0

    if token.get("mintAuthority"):
        warnings.append("Mint authority enabled")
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

    if token.get("freezeAuthority"):
        warnings.append("Freeze authority enabled")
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

    for item in payload.get("risks", []):
        if not isinstance(item, dict):
            continue

        description = str(
            item.get("description") or item.get("name") or "Risk detected"
        )[:200]

        level = str(item.get("level", "")).lower()
        warnings.append(description)

        if level in ("danger", "critical", "high"):
            risk += 20
        elif level in ("warn", "warning", "medium"):
            risk += 10
        else:
            risk += 5

    return {
        "available": True,
        "provider": "RugCheck",
        "riskScore": clamp(risk),
        "warnings": warnings[:30],
        "checks": checks
    }


# ==========================================================
# COMPLETE BUYER REPORT
# ==========================================================

def analyze_token(network_key, address):
    if network_key not in NETWORKS:
        raise ValueError("Invalid network.")

    address = address.strip()

    if not re.fullmatch(r"[A-Za-z0-9]{20,100}", address):
        raise ValueError("Invalid token contract address.")

    cache_key = network_key + ":" + address.lower()

    with analysis_lock:
        cached = analysis_cache.get(cache_key)
        if cached and time.time() - cached["time"] < 300:
            return cached["data"]

    if network_key == "solana":
        security = solana_security(address)
    else:
        security = evm_security(network_key, address)

    with lock:
        matching = [
            p for p in pools_cache
            if p["network"] == network_key
            and p["tokenAddress"].lower() == address.lower()
        ]

    market = matching[0] if matching else None

    if security["riskScore"] >= 60:
        assessment = "HIGH RISK"
    elif security["riskScore"] >= 30:
        assessment = "CAUTION"
    elif market and market["liquidity"] < 1000:
        assessment = "LOW LIQUIDITY"
    else:
        assessment = "NO MAJOR FLAGS DETECTED"

    report = {
        "ok": True,
        "network": network_key,
        "networkName": NETWORKS[network_key]["name"],
        "tokenAddress": address,
        "assessment": assessment,
        "security": security,
        "opportunityScore": market["score"] if market else None,
        "marketRiskScore": market["riskScore"] if market else None,
        "market": market,
        "generated": now(),
        "limitations": [
            "Automated screening is not a full security audit.",
            "Low detected risk does not prove a token is safe.",
            "Market scores are not price predictions.",
            "Provider data may be incomplete or delayed."
        ]
    }

    with analysis_lock:
        analysis_cache[cache_key] = {
            "time": time.time(),
            "data": report
        }

    return report


# ==========================================================
# WEBSITE
# ==========================================================

HTML = r"""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>CoinSentraAI Buyer Beta</title>

<style>
*{box-sizing:border-box}
body{margin:0;background:#080a12;color:#eeeefb;font-family:Arial,sans-serif}
header{padding:22px 16px;background:#101020;border-bottom:1px solid #302852}
.logo{font-size:27px;font-weight:bold;color:#a78bfa}
.subtitle{font-size:12px;color:#aaa9c7;margin-top:6px}
.status{font-size:12px;color:#73f4ae;margin-top:12px}
main{max-width:1150px;margin:auto;padding:16px}
h2{font-size:19px;margin:22px 0 12px}
.stats{display:grid;grid-template-columns:repeat(2,1fr);gap:10px;margin-bottom:18px}
.stat,.panel,.token{background:#111323;border:1px solid #292944;border-radius:12px;padding:14px}
.stat-label{font-size:11px;color:#aaa9c7}
.stat-value{font-size:25px;color:#b6a0ff;font-weight:bold;margin-top:8px}
.toolbar{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}
input,select,button{background:#17172a;color:#eeeefb;border:1px solid #45406c;border-radius:8px;padding:12px;font-size:13px}
input{flex:1;min-width:120px}
button{cursor:pointer}
button:disabled{opacity:.5}
.primary{background:#453276}
.notice{background:#151426;border:1px solid #383052;padding:13px;border-radius:10px;color:#c5c4dc;font-size:12px;line-height:1.6;margin:14px 0}
#message{font-size:12px;color:#aaa9c7;line-height:1.6;margin:12px 0}
.token{margin-bottom:11px;overflow-wrap:anywhere}
.token-top{display:flex;justify-content:space-between;gap:10px}
.token-name{font-size:17px;font-weight:bold}
.token-symbol{font-size:12px;color:#aaa9c7;margin-top:5px}
.score{font-size:22px;color:#73f4ae;font-weight:bold;text-align:right}
.score-label{font-size:10px;color:#aaa9c7;text-align:right}
.badge{display:inline-block;padding:5px 8px;border-radius:6px;font-size:10px;font-weight:bold;margin-top:9px}
.green{background:#123c2d;color:#73f4ae}
.yellow{background:#38301a;color:#ffd56b}
.red{background:#461e2a;color:#ff899f}
.metrics{display:grid;grid-template-columns:repeat(2,1fr);gap:8px;margin-top:14px}
.metric{background:#0b0d18;padding:10px;border-radius:7px}
.metric-label{font-size:10px;color:#999ab8}
.metric-value{font-size:14px;font-weight:bold;margin-top:6px}
.address{font-size:11px;color:#a78bfa;margin-top:12px;word-break:break-all}
.links{display:flex;gap:12px;flex-wrap:wrap;margin-top:12px}
.links a{color:#b9a6ff;text-decoration:none;font-size:12px}
.analyze{width:100%;margin-top:13px;background:#33275a}
.empty{text-align:center;padding:30px;color:#aaa9c7}
#report{display:none;margin-top:15px}
.check{padding:10px;background:#0b0d18;border-radius:7px;margin:7px 0;font-size:12px;overflow-wrap:anywhere}
.passed{color:#73f4ae}.warning{color:#ff899f}.unknown{color:#ffd56b}
.small{font-size:11px;color:#aaa9c7;line-height:1.7}
footer{text-align:center;padding:25px;color:#777892;font-size:11px;line-height:1.7}
@media(min-width:700px){.stats{grid-template-columns:repeat(4,1fr)}.metrics{grid-template-columns:repeat(4,1fr)}}
</style>
</head>

<body>
<header>
 <div class="logo">CoinSentraAI</div>
 <div class="subtitle">MULTI-CHAIN CRYPTO INTELLIGENCE</div>
 <div class="status" id="status">● STARTING</div>
</header>

<main>

<div class="stats">
 <div class="stat"><div class="stat-label">Total Pools</div><div class="stat-value" id="total">0</div></div>
 <div class="stat"><div class="stat-label">Solana</div><div class="stat-value" id="sol">0</div></div>
 <div class="stat"><div class="stat-label">Ethereum + BNB + Base</div><div class="stat-value" id="evm">0</div></div>
 <div class="stat"><div class="stat-label">Opportunity 70+</div><div class="stat-value" id="opportunities">0</div></div>
</div>

<div class="notice">
 <b>CoinSentraAI Buyer Beta 6.1</b><br>
 Discover new tokens on four blockchains. Research liquidity,
 volume, market conditions and available security warnings.
 Research only. No automatic purchases or wallet connections.
</div>

<h2>Four-Chain Coin Scanner</h2>

<div class="toolbar">
 <select id="network" onchange="render()">
  <option value="all">All Networks</option>
  <option value="solana">Solana</option>
  <option value="ethereum">Ethereum</option>
  <option value="bnb">BNB Chain</option>
  <option value="base">Base</option>
 </select>

 <select id="filter" onchange="render()">
  <option value="all">All Tokens</option>
  <option value="opportunities">Opportunity 70+</option>
  <option value="risk">Market Risk 60+</option>
  <option value="liquid">Liquidity $1,000+</option>
 </select>

 <select id="sort" onchange="render()">
  <option value="score">Opportunity Score</option>
  <option value="liquidity">Liquidity</option>
  <option value="volume">Volume</option>
  <option value="age">Newest First</option>
 </select>

 <button class="primary" onclick="loadPools()">Refresh</button>
</div>

<div id="message">Loading market data...</div>
<section id="tokens"></section>

<h2>Search Any Token</h2>

<div class="panel">
 <div class="small">Search by token name, symbol or contract address.</div>
 <div class="toolbar">
  <select id="searchNetwork">
   <option value="solana">Solana</option>
   <option value="ethereum">Ethereum</option>
   <option value="bnb">BNB Chain</option>
   <option value="base">Base</option>
  </select>
  <input id="query" placeholder="Token name, symbol or address">
  <button class="primary" onclick="searchTokens()">Search</button>
 </div>
 <div id="searchResults"></div>
</div>

<div id="report" class="panel">
 <h2>Buyer Research Report</h2>
 <div id="reportContent"></div>
</div>

<div class="notice">
 <b>Risk disclaimer:</b> Market opportunity and security risk are
 separate measurements. A low security risk score does not prove
 that a token is safe. Automated checks are not complete audits.
</div>

</main>

<footer>
 CoinSentraAI Buyer Beta 6.1<br>
 Market data: GeckoTerminal<br>
 EVM security: GoPlus<br>
 Solana security: RugCheck<br>
 Research only. No profit guarantees.
</footer>

<script>
let pools=[];
let loading=false;

function n(v){
 const x=Number(v);
 return Number.isFinite(x)?x:0;
}

function money(v){
 v=n(v);
 if(v>=1e9)return "$"+(v/1e9).toFixed(2)+"B";
 if(v>=1e6)return "$"+(v/1e6).toFixed(2)+"M";
 if(v>=1000)return "$"+(v/1000).toFixed(2)+"K";
 return "$"+v.toFixed(v<1?6:2);
}

function esc(v){
 return String(v??"").replace(/[&<>"']/g,c=>({
 "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"
 })[c]);
}

async function loadPools(){
 if(loading)return;
 loading=true;
 document.getElementById("status").textContent="● UPDATING FOUR NETWORKS";

 try{
  const r=await fetch("/api/pools",{cache:"no-store"});
  const d=await r.json();
  if(!r.ok||!d.ok)throw Error(d.error||"Data unavailable");

  pools=d.pools||[];

  document.getElementById("total").textContent=pools.length;
  document.getElementById("sol").textContent=pools.filter(p=>p.network==="solana").length;
  document.getElementById("evm").textContent=pools.filter(p=>p.network!=="solana").length;
  document.getElementById("opportunities").textContent=pools.filter(p=>p.score>=70).length;

  document.getElementById("status").textContent="● MARKET DATA CONNECTED";

  const errors=Object.keys(d.errors||{});
  document.getElementById("message").textContent=
   "Last update: "+(d.updated?new Date(d.updated).toLocaleString():"Waiting")+
   (errors.length?". Networks with errors: "+errors.join(", "):"")+
   ". Refresh interval: 90 seconds.";

  render();
 }catch(e){
  document.getElementById("status").textContent="● DATA ISSUE";
  document.getElementById("message").textContent=e.message;
 }finally{
  loading=false;
 }
}

function card(p){
 let badge="WATCH",cls="yellow";
 if(p.riskScore>=60){badge="HIGH MARKET RISK";cls="red";}
 else if(p.score>=70){badge="OPPORTUNITY TO RESEARCH";cls="green";}

 return `
 <article class="token">
  <div class="token-top">
   <div>
    <div class="token-name">${esc(p.name)}</div>
    <div class="token-symbol">${esc(p.symbol)} · ${esc(p.networkName)}</div>
    <span class="badge ${cls}">${badge}</span>
   </div>
   <div>
    <div class="score">${n(p.score)}/100</div>
    <div class="score-label">OPPORTUNITY</div>
   </div>
  </div>

  <div class="metrics">
   <div class="metric"><div class="metric-label">Price</div><div class="metric-value">${money(p.price)}</div></div>
   <div class="metric"><div class="metric-label">Liquidity</div><div class="metric-value">${money(p.liquidity)}</div></div>
   <div class="metric"><div class="metric-label">24h Volume</div><div class="metric-value">${money(p.volume)}</div></div>
   <div class="metric"><div class="metric-label">Market Cap / FDV</div><div class="metric-value">${money(p.marketCap)}</div></div>
   <div class="metric"><div class="metric-label">Pool Age</div><div class="metric-value">${esc(p.age)}</div></div>
   <div class="metric"><div class="metric-label">Market Risk</div><div class="metric-value">${n(p.riskScore)}/100</div></div>
  </div>

  <div class="address">Contract: ${esc(p.tokenAddress)}</div>

  <div class="links">
   <a href="${esc(p.dex)}" target="_blank" rel="noopener">DEX Screener</a>
   <a href="${esc(p.explorer)}" target="_blank" rel="noopener">Explorer</a>
  </div>

  <button class="analyze" onclick="analyze('${esc(p.network)}','${esc(p.tokenAddress)}')">
   Analyze Before Buying
  </button>
 </article>`;
}

function render(){
 const network=document.getElementById("network").value;
 const filter=document.getElementById("filter").value;
 const sort=document.getElementById("sort").value;

 let list=pools.slice();

 if(network!=="all")list=list.filter(p=>p.network===network);
 if(filter==="opportunities")list=list.filter(p=>p.score>=70);
 if(filter==="risk")list=list.filter(p=>p.riskScore>=60);
 if(filter==="liquid")list=list.filter(p=>p.liquidity>=1000);

 if(sort==="score")list.sort((a,b)=>b.score-a.score);
 if(sort==="liquidity")list.sort((a,b)=>b.liquidity-a.liquidity);
 if(sort==="volume")list.sort((a,b)=>b.volume-a.volume);
 if(sort==="age")list.sort((a,b)=>a.ageSeconds-b.ageSeconds);

 document.getElementById("tokens").innerHTML=
  list.length?list.map(card).join():'<div class="empty">No matching tokens found.</div>';
}

async function searchTokens(){
 const network=document.getElementById("searchNetwork").value;
 const query=document.getElementById("query").value.trim();
 const output=document.getElementById("searchResults");

 if(!query){output.textContent="Enter a token name or address.";return;}

 output.textContent="Searching...";

 try{
  const url="/api/search?network="+encodeURIComponent(network)+"&q="+encodeURIComponent(query);
  const r=await fetch(url);
  const d=await r.json();
  if(!r.ok||!d.ok)throw Error(d.error||"Search failed");

  output.innerHTML=d.results.length?
   d.results.map(card).join():'<div class="empty">No pools found.</div>';
 }catch(e){output.textContent="Search error: "+e.message;}
}

async function analyze(network,address){
 const box=document.getElementById("report");
 const content=document.getElementById("reportContent");

 box.style.display="block";
 content.textContent="Checking token security...";
 box.scrollIntoView({behavior:"smooth"});

 try{
  const url="/api/analyze?network="+encodeURIComponent(network)+
   "&address="+encodeURIComponent(address);

  const r=await fetch(url);
  const d=await r.json();
  if(!r.ok||!d.ok)throw Error(d.error||"Analysis failed");

  const s=d.security||{};
  let html=`
   <h3>${esc(d.assessment)}</h3>
   <div class="small">${esc(d.networkName)} · ${esc(d.tokenAddress)}</div>

   <div class="metrics">
    <div class="metric"><div class="metric-label">Security Risk</div>
     <div class="metric-value">${s.riskScore}/100</div></div>
    <div class="metric"><div class="metric-label">Provider</div>
     <div class="metric-value">${esc(s.provider)}</div></div>
    <div class="metric"><div class="metric-label">Opportunity</div>
     <div class="metric-value">${d.opportunityScore===null?"Unavailable":d.opportunityScore+"/100"}</div></div>
    <div class="metric"><div class="metric-label">Market Risk</div>
     <div class="metric-value">${d.marketRiskScore===null?"Unknown":d.marketRiskScore+"/100"}</div></div>
   </div>
   <h3>Security checks</h3>`;

  html+=(s.checks||[]).map(c=>{
   let cls=c.status==="PASSED"?"passed":c.status==="WARNING"?"warning":"unknown";
   return `<div class="check">${esc(c.name)}: <strong class="${cls}">${esc(c.status)}</strong></div>`;
  }).join("");

  html+="<h3>Warnings</h3>";

  html+=s.warnings&&s.warnings.length?
   s.warnings.map(w=>`<div class="check warning">⚠ ${esc(w)}</div>`).join():
   '<div class="check">No warnings returned. This does not prove safety.</div>';

  if(s.buyTax!==undefined){
   html+=`<div class="check">Buy tax: ${n(s.buyTax)}% · Sell tax: ${n(s.sellTax)}%</div>`;
  }

  if(d.market){
   html+=`<h3>Market data</h3>
    <div class="metrics">
     <div class="metric"><div class="metric-label">Liquidity</div><div class="metric-value">${money(d.market.liquidity)}</div></div>
     <div class="metric"><div class="metric-label">Volume</div><div class="metric-value">${money(d.market.volume)}</div></div>
     <div class="metric"><div class="metric-label">Price</div><div class="metric-value">${money(d.market.price)}</div></div>
     <div class="metric"><div class="metric-label">Age</div><div class="metric-value">${esc(d.market.age)}</div></div>
    </div>`;
  }else{
   html+='<div class="check">No matching pool in the current scanner cache.</div>';
  }

  html+="<h3>Limitations</h3>";
  html+=(d.limitations||[]).map(x=>`<div class="check">${esc(x)}</div>`).join();
  html+=`<div class="small">Generated: ${esc(d.generated)}</div>`;

  content.innerHTML=html;
 }catch(e){content.textContent="Analysis error: "+e.message;}
}

loadPools();
setInterval(loadPools,90000);
</script>
</body>
</html>
"""


# ==========================================================
# HTTP ROUTES
# ==========================================================

class Handler(BaseHTTPRequestHandler):

    def send_data(self, status, content, content_type):
        data = content.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, status, data):
        self.send_data(
            status,
            json.dumps(data, ensure_ascii=False),
            "application/json; charset=utf-8"
        )

    def do_GET(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)

        if parsed.path == "/":
            self.send_data(
                200, HTML, "text/html; charset=utf-8"
            )
            return

        if parsed.path == "/health":
            self.send_json(200, {
                "ok": True,
                "service": "CoinSentraAI Buyer Beta 6.1",
                "networks": list(NETWORKS.keys()),
                "updated": last_update
            })
            return

        if parsed.path == "/api/pools":
            with lock:
                snapshot = list(pools_cache)
                updated = last_update
                errors = dict(network_errors)

            if updated is None:
                self.send_json(503, {
                    "ok": False,
                    "error": "Market data is loading.",
                    "errors": errors
                })
                return

            self.send_json(200, {
                "ok": True,
                "pools": snapshot,
                "count": len(snapshot),
                "updated": updated,
                "errors": errors
            })
            return

        if parsed.path == "/api/search":
            try:
                network = params.get("network", [""])[0].lower()
                query = params.get("q", [""])[0]
                results = search_tokens(query, network)

                self.send_json(200, {
                    "ok": True,
                    "results": results,
                    "count": len(results)
                })
            except Exception as error:
                self.send_json(400, {
                    "ok": False,
                    "error": str(error)[:250]
                })
            return

        if parsed.path == "/api/analyze":
            try:
                network = params.get("network", [""])[0].lower()
                address = params.get("address", [""])[0]
                result = analyze_token(network, address)
                self.send_json(200, result)

            except HTTPError as error:
                self.send_json(502, {
                    "ok": False,
                    "error": "Security provider HTTP error: " + str(error.code)
                })
            except Exception as error:
                self.send_json(400, {
                    "ok": False,
                    "error": str(error)[:250]
                })
            return

        self.send_data(404, "Not found", "text/plain")

    def log_message(self, format_string, *args):
        return


# ==========================================================
# START
# ==========================================================

def main():
    worker = threading.Thread(
        target=market_worker,
        daemon=True
    )
    worker.start()

    server = ThreadingHTTPServer((HOST, PORT), Handler)

    print("====================================")
    print("CoinSentraAI Buyer Beta 6.1")
    print("====================================")
    print("Server port:", PORT)
    print("Solana: ENABLED")
    print("Ethereum: ENABLED")
    print("BNB Chain: ENABLED")
    print("Base: ENABLED")
    print("Buyer research: ENABLED")
    print("Automatic trading: DISABLED")
    print("====================================")

    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
