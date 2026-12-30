import os
import httpx
from dotenv import load_dotenv

load_dotenv()

token = os.getenv("WHATSAPP_TOKEN", "").strip()
phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()

url = f"https://graph.facebook.com/v22.0/{phone_id}/messages"
headers = {"Authorization": f"Bearer {token}"}
payload = {
    "messaging_product": "whatsapp",
    "to": "917002498166",
    "type": "template",
    "template": {
        "name": "3p_direct_integration_test_template",
        "language": {"code": "en_US"},
    },
}

resp = httpx.post(url, headers=headers, json=payload, timeout=15.0)
print("Status:", resp.status_code)
print("Response:", resp.text)