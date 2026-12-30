# # uvicorn middleware:app --host 127.0.0.1 --port 7094 
# import os
# import hmac
# import requests
# from dotenv import load_dotenv
# from fastapi import APIRouter, HTTPException
# from pydantic import BaseModel
# from config import USER_AUTH_URL, DB_API_KEY

# load_dotenv()

# router = APIRouter()

# USER_DB = os.getenv("HANA_USER_SCHEMA")
# USER_TABLE = os.getenv("HANA_USER_TABLE")

# hana_auth_session = requests.Session()


# class LoginRequest(BaseModel):
#     username: str
#     password: str


# def authenticate_user(username: str, password: str) -> int | str | None:
#     """Fetches user records via URL parameters and loops through rows to match U_ID."""
#     clean_user = username.strip()

#     headers = {
#         "QIKCHAT-API-KEY": DB_API_KEY,
#     }

#     params = {
#         "username": clean_user,
#         "password": password,
#     }

#     response = hana_auth_session.get(
#         USER_AUTH_URL,
#         headers=headers,
#         params=params,
#         timeout=30,
#     )
#     response.raise_for_status()
#     data = response.json()

#     rows = (
#         data
#         if isinstance(data, list)
#         else data.get("value") or data.get("results") or data.get("data") or []
#     )
#     if not rows or not isinstance(rows, list):
#         return None

#     for row in rows:
#         db_user = str(
#             row.get("U_NAME") or row.get("username") or row.get("userName") or ""
#         ).strip()
#         db_pass = str(row.get("U_PASSWORD") or row.get("password") or "")

#         if db_user.lower() == clean_user.lower() and hmac.compare_digest(db_pass, password):
#             return row.get("U_ID") or row.get("userId")

#     return None


# @router.post("/api/v1/login")
# def login(request: LoginRequest):
#     if not request.username.strip() or not request.password:
#         raise HTTPException(status_code=400, detail="Username and password are required.")

#     try:
#         u_id = authenticate_user(request.username, request.password)
#         if u_id is not None:
#             return {
#                 "status": "success",
#                 "U_ID": u_id,
#                 "username": request.username.strip(),
#             }
#     except requests.exceptions.RequestException as e:
#         raise HTTPException(status_code=502, detail=f"Database connection error: {str(e)}")

#     raise HTTPException(status_code=401, detail="Invalid username or password.")

import os
import requests
from dotenv import load_dotenv
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from config import DB_API_KEY,CONV_SELECT_URL
from cryptography.hazmat.primitives.ciphers.aead import AESSIV
import base64

load_dotenv()

router = APIRouter()

USER_DB = os.getenv("HANA_USER_SCHEMA")
USER_TABLE = os.getenv("HANA_USER_TABLE")

hana_auth_session = requests.Session()

key = bytes.fromhex(os.environ["PASSWORD_KEY"])

cipher = AESSIV(key)

def encrypt(text):
    encrypted = cipher.encrypt(text.encode(), [])
    return base64.urlsafe_b64encode(encrypted).decode().rstrip("=")

def decrypt(token):
    data = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    return cipher.decrypt(data, []).decode()

class LoginRequest(BaseModel):
    username: str
    password: str


def authenticate_user(username: str, password: str) -> int | str | None:
    """Fetches user records via URL parameters and loops through rows to match U_ID."""
    user_n=username.strip()
    encrypt_pass=encrypt(password)

    sql = f"""
        SELECT "U_ID","U_PASSWORD"
        FROM "PAI_AI"."AI_USERS"
        WHERE "U_NAME" = '{user_n}'
        """

    headers = {
        "QIKCHAT-API-KEY": DB_API_KEY,
    }

    response = requests.get(
                CONV_SELECT_URL,
                headers=headers,
                params={"query": sql},
                timeout=30,
            )
    response.raise_for_status()
    data = response.json()

    rows = (
        data
        if isinstance(data, list)
        else data.get("value") or data.get("results") or data.get("data") or []
    )
    if not rows or not isinstance(rows, list):
        return None

    for row in rows:
        user_id = str(row.get("U_ID"))
        user_pass = str(row.get("U_PASSWORD"))

        if user_pass.strip()==encrypt_pass.strip():
            return user_id
    
    return None


@router.post("/api/v1/login")
def login(request: LoginRequest):
    if not request.username.strip() or not request.password:
        raise HTTPException(status_code=400, detail="Username and password are required.")

    try:
        u_id = authenticate_user(request.username, request.password)
        if u_id is not None:
            return {
                "status": "success",
                "U_ID": u_id,
                "username": request.username.strip(),
            }
    except requests.exceptions.RequestException as e:
        raise HTTPException(status_code=502, detail=f"Database connection error: {str(e)}")

    raise HTTPException(status_code=401, detail="Invalid username or password.")