
# ============================================================
# COINSENTRA AI PRO — EARLY ACCESS WEBSITE
# €9.99/month planned price — NO PAYMENTS ACTIVATED
# ============================================================
import os
import time
import re
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Neon early-access database

def create_early_access_table():
    database_url = os.getenv("DATABASE_URL")

    if not database_url:
        print("EARLY ACCESS: DATABASE_URL is not configured.")
        return False

    try:
        import psycopg

        with psycopg.connect(database_url) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS public.pro_early_access (
                        id BIGSERIAL PRIMARY KEY,
                        email TEXT NOT NULL UNIQUE,
                        consent BOOLEAN NOT NULL DEFAULT FALSE,
                        status TEXT NOT NULL DEFAULT 'early_access',
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );
                """)
            conn.commit()

        print("EARLY ACCESS: Neon table ready.")
        return True

    except Exception as exc:
        print("EARLY ACCESS DATABASE ERROR:", str(exc))
        return False


def save_early_access(email_address, consent):
    email_address = str(email_address or "").strip().lower()

    if not consent:
        return False, "Please agree to be contacted about PRO early access."

    if len(email_address) > 254 or not re.fullmatch(
        r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+",
        email_address
    ):
        return False, "Please enter a valid email address."

    database_url = os.getenv("DATABASE_URL")

    if not database_url:
        return False, "Signup is temporarily unavailable. Please try again later."

    try:
        import psycopg

        with psycopg.connect(database_url) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO public.pro_early_access
                        (email, consent, status)
                    VALUES (%s, TRUE, 'early_access')
                    ON CONFLICT (email)
                    DO UPDATE SET consent = TRUE
                    RETURNING id;
                """, (email_address,))
                cur.fetchone()
            conn.commit()

        return True, "Your email has been registered for CoinSentraAI PRO early access."

    except Exception as exc:
        print("EARLY ACCESS SAVE ERROR:", str(exc))
        return False, "Could not save your signup. Please try again later."


# PRO landing page

PRO_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CoinSentraAI PRO</title>
<style>
*{box-sizing:border-box}
body{
    margin:0;
    background:#080d18;
    color:#eaf1ff;
    font-family:Arial,sans-serif;
}
.container{
    max-width:850px;
    margin:55px auto;
    padding:25px;
}
.panel{
    background:#111b2d;
    border:1px solid #263957;
    border-radius:18px;
    padding:30px;
}
.logo{
    color:#36d9ff;
    font-size:15px;
    letter-spacing:3px;
    font-weight:bold;
}
h1{
    font-size:38px;
    margin:20px 0 10px;
}
h1 span{color:#36d9ff}
.subtitle{
    color:#aabbd3;
    line-height:1.6;
}
.price{
    font-size:38px;
    font-weight:bold;
    margin:25px 0;
}
.price small{
    font-size:15px;
    color:#aabbd3;
    font-weight:normal;
}
ul{
    line-height:2;
    padding-left:22px;
    color:#d5e1f4;
}
li::marker{color:#36d9ff}
form{
    margin-top:28px;
    border-top:1px solid #263957;
    padding-top:25px;
}
input[type=email]{
    width:100%;
    padding:15px;
    border-radius:9px;
    border:1px solid #354b6c;
    background:#080d18;
    color:white;
    font-size:16px;
}
.consent{
    display:flex;
    gap:10px;
    align-items:flex-start;
    color:#aabbd3;
    font-size:13px;
    line-height:1.5;
    margin:17px 0;
}
button{
    width:100%;
    padding:15px;
    border:0;
    border-radius:9px;
    background:#20c8ee;
    color:#06111c;
    font-size:16px;
    font-weight:bold;
    cursor:pointer;
}
button:disabled{opacity:.6}
#message{
    margin-top:17px;
    line-height:1.5;
    color:#36d9ff;
}
.small{
    color:#8498b5;
    font-size:12px;
    line-height:1.6;
    margin-top:25px;
}
</style>
</head>
<body>
<div class="container">
<div class="panel">
<div class="logo">COINSENTRA AI</div>
<h1>CoinSentraAI <span>PRO</span></h1>
<p class="subtitle">
Advanced crypto discovery and research across four blockchain networks.
Find tokens, investigate risks and evaluate market opportunities.
</p>

<div class="price">€9.99 <small>/ month — planned price</small></div>

<ul>
<li>Solana token discovery</li>
<li>Ethereum token discovery</li>
<li>BNB Chain token discovery</li>
<li>Base token discovery</li>
<li>Automated security and risk analysis</li>
<li>Market opportunity scoring</li>
<li>Research reports and token information</li>
</ul>

<form id="signup">
<input type="email" id="email" maxlength="254"
placeholder="Your email address" required>

<div class="consent">
<input type="checkbox" id="consent" required>
<label for="consent">
I agree that CoinSentraAI may store my email address and contact me
about PRO early access. I can request deletion of my information.
</label>
</div>

<!-- Hidden anti-spam field -->
<div style="position:absolute;left:-9999px" aria-hidden="true">
<input type="text" name="website" tabindex="-1" autocomplete="off">
</div>

<button id="submit" type="submit">Join PRO Early Access</button>
<div id="message" role="status"></div>
</form>

<p class="small">
Early access registration only. No payment is taken and no subscription
is activated by signing up. The €9.99 monthly price is planned and may
be confirmed before launch. Do not submit payment details here.
</p>
</div>
</div>

<script>
const form = document.getElementById("signup");
const message = document.getElementById("message");
const button = document.getElementById("submit");

form.addEventListener("submit", async function(event){
    event.preventDefault();

    if(!document.getElementById("consent").checked){
        message.textContent = "Please agree before submitting.";
        return;
    }

    button.disabled = true;
    message.textContent = "Submitting...";

    try{
        const response = await fetch("/api/early-access", {
            method:"POST",
            headers:{"Content-Type":"application/json"},
            body:JSON.stringify({
                email:document.getElementById("email").value,
                consent:document.getElementById("consent").checked,
                website:document.querySelector('[name="website"]').value
            })
        });

        const result = await response.json();
        message.textContent = result.message || "Request completed.";

        if(response.ok && result.success){
            form.reset();
        }
    }catch(error){
        message.textContent = "Connection error. Please try again.";
    }

    button.disabled = false;
});
</script>
</body>
</html>
"""


# Basic in-memory signup rate limit

_EARLY_ACCESS_REQUESTS = {}
_EARLY_ACCESS_LOCK = threading.Lock()


def early_access_rate_limited(ip_address):
    now = time.time()

    with _EARLY_ACCESS_LOCK:
        previous = [
            stamp for stamp in _EARLY_ACCESS_REQUESTS.get(ip_address, [])
            if now - stamp < 600
        ]

        if len(previous) >= 5:
            _EARLY_ACCESS_REQUESTS[ip_address] = previous
            return True

        previous.append(now)
        _EARLY_ACCESS_REQUESTS[ip_address] = previous
        return False


class CoinSentraHandler(BaseHTTPRequestHandler):

    def send_json(self, status_code, data):
        payload = json.dumps(data).encode("utf-8")

        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path in ("/", "/pro", "/early-access"):
            payload = PRO_PAGE.encode("utf-8")

            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)
            return

        if self.path == "/health":
            self.send_json(200, {
                "status": "ok",
                "application": "CoinSentraAI PRO",
                "payments": "disabled"
            })
            return

        self.send_json(404, {"error": "Not found"})

    def do_POST(self):
        if self.path != "/api/early-access":
            self.send_json(404, {"success": False, "message": "Not found."})
            return

        ip_address = self.client_address[0]

        if early_access_rate_limited(ip_address):
            self.send_json(429, {
                "success": False,
                "message": "Too many requests. Please try again later."
            })
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))

            if content_length <= 0 or content_length > 10000:
                self.send_json(400, {
                    "success": False,
                    "message": "Invalid request."
                })
                return

            body = self.rfile.read(content_length)
            data = json.loads(body.decode("utf-8"))

            # Honeypot: silently reject automated spam
            if data.get("website"):
                self.send_json(200, {
                    "success": True,
                    "message": "Thank you."
                })
                return

            success, message = save_early_access(
                data.get("email"),
                data.get("consent") is True
            )

            self.send_json(200 if success else 400, {
                "success": success,
                "message": message
            })

        except Exception as exc:
            print("EARLY ACCESS REQUEST ERROR:", str(exc))
            self.send_json(400, {
                "success": False,
                "message": "Invalid request. Please try again."
            })

    def log_message(self, format, *args):
        print("WEB:", format % args)


# Start the web application

def start_application():
    create_early_access_table()

    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "8080"))

    server = ThreadingHTTPServer((host, port), CoinSentraHandler)

    print("========================================")
    print("COINSENTRA AI PRO STARTED")
    print("Early access page: /")
    print("Health endpoint: /health")
    print("Payments: DISABLED")
    print("========================================")

    server.serve_forever()


if __name__ == "__main__":
    start_application()
