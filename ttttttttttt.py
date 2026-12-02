import os
import hmac
import requests
from dotenv import load_dotenv
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from config import USER_AUTH_URL, DB_API_KEY

load_dotenv()

router = APIRouter()

hana_auth_session = requests.Session()


def authenticate_user(username: str, password: str) -> int | str | None:
    """Verifies U_NAME and U_PASSWORD against SAP HANA and returns U_ID if valid."""
    safe_user = username.strip().replace("'", "''")
    safe_password=password

    headers = {
        "QIKCHAT-API-KEY": DB_API_KEY,
        "Content-Type": "application/json",
    }

    response = hana_auth_session.get(
        USER_AUTH_URL,
        headers=headers,
        timeout=30,
    )
    response.raise_for_status()
    data = response.json()

    users=data.get("value",[])
    matched_user=next(
        (user for user in users
        if user.get("U_NAME")==safe_user and
        user.get("U_PASSWORD")==safe_password and
        user.get("U_ACTIVE")=="Y"),
        None
    )

    if matched_user:
        print(matched_user)
        print(f"Login Successful for the user : {matched_user["U_ID"]}")

    else:
        print("Not authorized")



print(authenticate_user('Manager','PaiManager@123'))
    
