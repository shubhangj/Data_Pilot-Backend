from bigquery_client import bq_client
from passlib.context import CryptContext
import uuid
from datetime import datetime

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

def seed_user():
    email = "test@example.com"
    password = "password"
    hashed = pwd_context.hash(password)
    user_id = str(uuid.uuid4())
    created_at = datetime.utcnow().isoformat()
    
    rows = [{
        "user_id": user_id,
        "email": email,
        "hashed_password": hashed,
        "role": "admin",
        "created_at": created_at
    }]
    
    table_id = f"{bq_client.client.project}.{bq_client.ADMIN_DATASET}.users"
    
    # Check if exists first to avoid dupe errors or just let it fail/logging
    # We will just try insertion.
    
    errors = bq_client.client.insert_rows_json(table_id, rows)
    if not errors:
        print(f"Seeded user: {email}")
    else:
        print(f"Errors seeding user: {errors}")

if __name__ == "__main__":
    seed_user()
