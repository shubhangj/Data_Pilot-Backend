from google.cloud import bigquery
from google.oauth2 import service_account
from passlib.context import CryptContext
import os
import uuid
from datetime import datetime

# --- CONFIG ---
KEY_PATH = "gap-analysis-464608-1c77e4321ca4.json"
ADMIN_DATASET = "v3_admin_config"
DEMO_PROJECT_NAME = "demo-project"
DEMO_PROJECT_ID = "demo_project" # safe name
BACKUP_DATASET = "demo_backup"
BACKUP_TABLE = "userdata"
# --------------

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

def get_client():
    if os.path.exists(KEY_PATH):
        credentials = service_account.Credentials.from_service_account_file(KEY_PATH)
        return bigquery.Client(credentials=credentials, project=credentials.project_id)
    else:
        raise Exception(f"Key file {KEY_PATH} not found!")

def wipe_platform(client):
    print("\n--- WARNING: WIPING PLATFORM (Keeping Backups) ---")
    print("Scanning for 'v2_' and 'v3_' datasets...")
    
    datasets = list(client.list_datasets())
    deleted_count = 0
    
    for dataset in datasets:
        ds_id = dataset.dataset_id
        # Safety: Do NOT delete backup
        if ds_id == BACKUP_DATASET:
            continue
            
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
    # Reuse exact logic from reset_platform.py
    dataset_id = f"{client.project}.{ADMIN_DATASET}"
    dataset = bigquery.Dataset(dataset_id)
    dataset.location = "US"
    
    try:
        client.create_dataset(dataset, timeout=30)
        print(f"Created dataset {dataset_id}")
    except Exception as e:
        if "Already Exists" not in str(e): raise e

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
            bigquery.SchemaField("status", "STRING", mode="REQUIRED"),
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
        except Exception as e:
            if "Already Exists" not in str(e): print(f"Error {table_id}: {e}")

def setup_demo_data(client, admin_user_id):
    print("\n--- Setting up Demo Project & Data ---")
    
    # 1. Create Project Record
    created_at = datetime.utcnow().isoformat()
    rows = [{
        "project_id": DEMO_PROJECT_ID,
        "owner_user_id": admin_user_id,
        "name": DEMO_PROJECT_NAME,
        "created_at": created_at
    }]
    job = client.load_table_from_json(rows, f"{client.project}.{ADMIN_DATASET}.projects")
    job.result()
    print(f"Project '{DEMO_PROJECT_NAME}' created.")

    # 2. Create Layers
    layers = ["source", "mda", "gda", "cda"]
    for layer in layers:
        ds_id = f"v3_proj_{DEMO_PROJECT_ID}_{layer}"
        full_ds_id = f"{client.project}.{ds_id}"
        ds = bigquery.Dataset(full_ds_id)
        ds.location = "US"
        try:
            client.create_dataset(ds)
            print(f"Created layer dataset: {ds_id}")
        except Exception as e:
            print(f"Layer {ds_id} error: {e}")

    # 3. Restore ALL Source Data from Backup
    # Target: v3_proj_{DEMO_PROJECT_ID}_source
    # Source: {BACKUP_DATASET}
    
    backup_ds = f"{client.project}.{BACKUP_DATASET}"
    target_ds_id = f"v3_proj_{DEMO_PROJECT_ID}_source"
    target_ds_ref = f"{client.project}.{target_ds_id}"
    
    print(f"Restoring data from {BACKUP_DATASET} to {target_ds_id}...")
    
    try:
        tables = list(client.list_tables(backup_ds))
        if not tables:
             print("WARNING: Backup dataset is empty! No tables restored.")
        
        for t in tables:
            table_id = t.table_id
            backup_table_ref = f"{backup_ds}.{table_id}"
            target_table_ref = f"{target_ds_ref}.{table_id}"
            
            print(f" - Restoring {table_id}...")
            # Copy Table
            job = client.copy_table(backup_table_ref, target_table_ref)
            job.result() 
            
            # Register Resource
            register_resource(client, table_id, "source", target_table_ref, "Initial Backup Load")
            
        print(f"Restored {len(tables)} tables to SOURCE layer.")
        
    except Exception as e:
        print(f"Failed to restore source data: {e}")

    # 4. Empty Layers (MDA/GDA/CDA)
    # User requested all other layers to be empty initially.
    print("Skipping MDA/GDA/CDA creation (Leaving empty for Agent/User to build).")


def register_resource(client, r_id, layer, bq_uri, script):
    rows = [{
        "resource_id": r_id,
        "project_id": DEMO_PROJECT_ID,
        "layer": layer,
        "type": "TABLE",
        "bq_uri": bq_uri,
        "created_at": datetime.utcnow().isoformat(),
        "transformation_script": script
    }]
    job = client.load_table_from_json(rows, f"{client.project}.{ADMIN_DATASET}.resources")
    job.result()

def create_admin_user(client):
    email = "admin@datapilot.com"
    password = "admin123"
    hashed = pwd_context.hash(password)
    user_id = str(uuid.uuid4())
    
    rows = [{
        "user_id": user_id,
        "email": email,
        "hashed_password": hashed,
        "role": "Product Owner",
        "created_at": datetime.utcnow().isoformat()
    }]
    
    job = client.load_table_from_json(rows, f"{client.project}.{ADMIN_DATASET}.users")
    job.result()
    print(f"User {email} created.")
    return user_id

def reset_demo_env():
    """Triggers the full demo reset process."""
    try:
        print("!!! DEMO RESET STARTED !!!")
        client = get_client()
        wipe_platform(client)
        create_admin_schema(client)
        admin_id = create_admin_user(client)
        setup_demo_data(client, admin_id)
        
        print("\nDemo Ready! Login with admin@datapilot.com / admin123")
        return True
    except Exception as e:
        print(f"Demo Reset failed: {e}")
        raise e

if __name__ == "__main__":
    reset_demo_env()
