from google.cloud import bigquery
from google.oauth2 import service_account
import os

# Hardcoded for reliability in this context
KEY_PATH = "gap-analysis-464608-1c77e4321ca4.json"

def get_client():
    if os.path.exists(KEY_PATH):
        credentials = service_account.Credentials.from_service_account_file(KEY_PATH)
        return bigquery.Client(credentials=credentials, project=credentials.project_id)
    else:
        raise Exception(f"Key file {KEY_PATH} not found!")

def fix_typo():
    client = get_client()
    table_ref = f"{client.project}.demo_backup.table_1"
    
    try:
        table = client.get_table(table_ref)
        schema_names = [f.name for f in table.schema]
        
        if "verfication_type" in schema_names:
            print(f"Found typo 'verfication_type' in {table_ref}. Renaming...")
            
            # BigQuery SQL to rename column
            query = f"ALTER TABLE `{table_ref}` RENAME COLUMN `verfication_type` TO `verification_type`"
            
            job = client.query(query)
            job.result()
            print("Successfully renamed column to 'verification_type'.")
        elif "verification_type" in schema_names:
            print("Column 'verification_type' already exists. No action needed.")
        else:
            print(f"Neither 'verfication_type' nor 'verification_type' found in {schema_names}")
            
    except Exception as e:
        print(f"Error: {e}")

if __name__ == "__main__":
    fix_typo()
