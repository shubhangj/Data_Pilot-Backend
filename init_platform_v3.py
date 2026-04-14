from google.cloud import bigquery
from google.oauth2 import service_account
from passlib.context import CryptContext
import os
import uuid
from datetime import datetime

# --- CONFIG ---
KEY_PATH = "gap-analysis-464608-1c77e4321ca4.json"
ADMIN_DATASET = "v3_admin_config" # V3 Dataset
# --------------

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

def get_client():
    if os.path.exists(KEY_PATH):
        credentials = service_account.Credentials.from_service_account_file(KEY_PATH)
        return bigquery.Client(credentials=credentials, project=credentials.project_id)
    else:
        # Fallback for when running in Cloud Run or with default credentials
        try:
             return bigquery.Client()
        except:
             raise Exception(f"Key file {KEY_PATH} not found and default auth failed!")

def create_admin_schema(client):
    dataset_id = f"{client.project}.{ADMIN_DATASET}"
    dataset = bigquery.Dataset(dataset_id)
    dataset.location = "US"
    
    try:
        client.create_dataset(dataset, timeout=30)
        print(f"Created dataset {dataset_id}")
    except Exception as e:
        if "Already Exists" in str(e):
            print(f"Dataset {dataset_id} already exists.")
        else:
            raise e

    # Tables definitions
    tables = {
        "users": [
            bigquery.SchemaField("user_id", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("email", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("hashed_password", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("role", "STRING", mode="REQUIRED"), # 'Product Owner', 'Data Engineer', 'Data Analyst'
            bigquery.SchemaField("created_at", "TIMESTAMP", mode="REQUIRED"),
        ],
        "projects": [
            bigquery.SchemaField("project_id", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("owner_user_id", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("name", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("created_at", "TIMESTAMP", mode="REQUIRED"),
        ],
        "project_access": [
            bigquery.SchemaField("project_id", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("user_id", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("role", "STRING", mode="REQUIRED"), # 'viewer', 'editor', 'owner' (Project level access, distinct from System Role)
            bigquery.SchemaField("created_at", "TIMESTAMP", mode="REQUIRED"),
        ],
        "resources": [
            bigquery.SchemaField("resource_id", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("project_id", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("layer", "STRING", mode="REQUIRED"), # source, raw, mda, gda, cda
            bigquery.SchemaField("type", "STRING", mode="REQUIRED"), # TABLE, VIEW
            bigquery.SchemaField("bq_uri", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("created_at", "TIMESTAMP", mode="REQUIRED"),
            bigquery.SchemaField("transformation_script", "STRING", mode="NULLABLE"),
        ]
    }

    for table_name, schema in tables.items():
        table_id = f"{dataset_id}.{table_name}"
        table = bigquery.Table(table_id, schema=schema)
        try:
            client.create_table(table)
            print(f"Created table {table_id}")
        except Exception as e:
            if "Already Exists" in str(e):
                print(f"Table {table_id} already exists.")
            else:
                print(f"Error creating table {table_id}: {e}")

def create_initial_user(client):
    print("\n--- Create Initial User (Product Owner) ---")
    email = input("Enter Product Owner Email: ").strip()
    password = input("Enter Product Owner Password: ").strip()
    
    if not email or not password:
        print("Email/Password cannot be empty.")
        return

    hashed = pwd_context.hash(password)
    user_id = str(uuid.uuid4())
    created_at = datetime.utcnow().isoformat()

    rows_to_insert = [
        {
            "user_id": user_id,
            "email": email,
            "hashed_password": hashed,
            "role": "Product Owner",
            "created_at": created_at
        }
    ]

    table_id = f"{client.project}.{ADMIN_DATASET}.users"
    errors = client.insert_rows_json(table_id, rows_to_insert)
    if errors == []:
        print(f"Product Owner {email} created successfully!")
    else:
        print(f"Encountered errors while inserting rows: {errors}")

if __name__ == "__main__":
    try:
        client = get_client()
        print(f"Connected to project: {client.project}")
        create_admin_schema(client)
        create_initial_user(client)
    except Exception as e:
        print(f"Setup failed: {e}")
