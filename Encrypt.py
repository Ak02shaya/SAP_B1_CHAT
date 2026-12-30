from auth import authenticate_user

print(authenticate_user("Test2","test123"))

# Get Key
from cryptography.hazmat.primitives.ciphers.aead import AESSIV
import base64
import os
from dotenv import load_dotenv

load_dotenv()

key = bytes.fromhex(os.environ["PASSWORD_KEY"])

cipher = AESSIV(key)

def encrypt(text):
    encrypted = cipher.encrypt(text.encode(), [])
    return base64.urlsafe_b64encode(encrypted).decode().rstrip("=")

def decrypt(token):
    data = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    return cipher.decrypt(data, []).decode()

e1=encrypt('test123')
print(e1)