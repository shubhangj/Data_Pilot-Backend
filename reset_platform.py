from google.cloud import bigquery
from google.oauth2 import service_account
from passlib.context import CryptContext
import os
import uuid
from datetime import datetime

# --- CONFIG ---
KEY_PATH = "gap-analysis-464608-1c77e4321ca4.json"
ADMIN_DATASET = "v3_admin_config"
# --------------

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

def get_client():
    if os.path.exists(KEY_PATH):
        credentials = service_account.Credentials.from_service_account_file(KEY_PATH)
        return bigquery.Client(credentials=credentials, project=credentials.project_id)
    else:
        raise Exception(f"Key file {KEY_PATH} not found!")

def wipe_platform(client):
    print("\n--- WARNING: WIPING PLATFORM ---")
    print("Scanning for 'v2_' and 'v3_' datasets...")
    
    datasets = list(client.list_datasets())
    deleted_count = 0
    
    for dataset in datasets:
        ds_id = dataset.dataset_id
        if ds_id.startswith("v2_") or ds_id.startswith("v3_"):
            print(f"Deleting dataset: {ds_id}...")
            try:
                client.delete_dataset(ds_id, delete_contents=True, not_found_ok=True)
                deleted_count += 1
            except Exception as e:
                print(f"Failed to delete {ds_id}: {e}")
                
    print(f"Deleted {deleted_count} datasets.")
    print("--------------------------------")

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
            bigquery.SchemaField("role", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("created_at", "TIMESTAMP", mode="REQUIRED"),
        ],
        "projects": [
            bigquery.SchemaField("project_id", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("owner_user_id", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("name", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("created_at", "TIMESTAMP", mode="REQUIRED"),
        ],
        "resources": [
            bigquery.SchemaField("resource_id", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("project_id", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("layer", "STRING", mode="REQUIRED"), 
            bigquery.SchemaField("type", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("bq_uri", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("created_at", "TIMESTAMP", mode="REQUIRED"),
            bigquery.SchemaField("transformation_script", "STRING", mode="NULLABLE"),
        ],
        "project_access": [
            bigquery.SchemaField("project_id", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("user_id", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("role", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("created_at", "TIMESTAMP", mode="REQUIRED"),
        ],
        "approval_requests": [
            bigquery.SchemaField("request_id", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("project_id", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("requester_user_id", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("script_content", "STRING", mode="REQUIRED"),
            bigquery.SchemaField("status", "STRING", mode="REQUIRED"), # PENDING, APPROVED, REJECTED, EXECUTED
            bigquery.SchemaField("created_at", "TIMESTAMP", mode="REQUIRED"),
            bigquery.SchemaField("reviewed_by", "STRING", mode="NULLABLE"),
            bigquery.SchemaField("reviewed_at", "TIMESTAMP", mode="NULLABLE"),
            bigquery.SchemaField("review_comment", "STRING", mode="NULLABLE"),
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
    print("\n--- Create Product Owner (Admin) ---")
    email = input("Enter Admin Email: ").strip()
    password = input("Enter Admin Password: ").strip()
    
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
        print(f"User {email} created successfully!")
    else:
        print(f"Encountered errors while inserting rows: {errors}")

if __name__ == "__main__":
    try:
        print("!!! DESTRUCTIVE ACTION !!!")
        confirm = input("Are you sure you want to DELETE ALL v2_ and v3_ datasets? (type 'DELETE'): ")
        if confirm != "DELETE":
            print("Aborted.")
            exit()
            
        client = get_client()
        wipe_platform(client)
        create_admin_schema(client)
        create_initial_user(client)
        print("\nPlatform Reset Complete. V3 is ready.")
        
    except Exception as e:
        print(f"Reset failed: {e}")
