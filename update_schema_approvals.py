
from google.cloud import bigquery
from bigquery_client import bq_client

def update_schema():
    if not bq_client.client:
        print("BigQuery client not initialized.")
        return

    dataset_ref = f"{bq_client.client.project}.{bq_client.ADMIN_DATASET}"
    table_id = f"{dataset_ref}.approval_requests"
    
    print(f"Creating/Updating table: {table_id}")
    
    schema = [
        bigquery.SchemaField("request_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("project_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("requester_user_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("script_content", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("status", "STRING", mode="REQUIRED"), # PENDING, APPROVED, REJECTED
        bigquery.SchemaField("created_at", "TIMESTAMP", mode="REQUIRED"),
        bigquery.SchemaField("reviewed_by", "STRING", mode="NULLABLE"),
        bigquery.SchemaField("reviewed_at", "TIMESTAMP", mode="NULLABLE"),
        bigquery.SchemaField("review_comment", "STRING", mode="NULLABLE"),
    ]
    
    try:
        # Check if exists
        try:
            bq_client.client.get_table(table_id)
            print("Table already exists.")
        except Exception:
            table = bigquery.Table(table_id, schema=schema)
            bq_client.client.create_table(table)
            print("Table created successfully.")
            
    except Exception as e:
        print(f"Error updating schema: {e}")

if __name__ == "__main__":
    update_schema()
