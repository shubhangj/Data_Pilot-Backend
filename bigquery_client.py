from google.cloud import bigquery
from google.oauth2 import service_account
import os

class BigQueryClient:
    def __init__(self, key_path: str = "gap-analysis-464608-1c77e4321ca4.json"):
        self.client = None
        if os.path.exists(key_path):
            try:
                credentials = service_account.Credentials.from_service_account_file(key_path)
                self.client = bigquery.Client(credentials=credentials, project=credentials.project_id)
                print(f"BigQuery Client initialized with project: {self.client.project}")
            except Exception as e:
                print(f"Failed to load credentials from {key_path}: {e}")
        else:
            print(f"Key file not found at {key_path}. initializing without explicit credentials (env var fallback).")
            # Fallback to default auth if available (e.g. gcloud auth application-default login)
            try:
                self.client = bigquery.Client()
                print(f"BigQuery Client initialized with default credentials, project: {self.client.project}")
            except Exception as e:
                 print(f"Failed to initialize BigQuery Client with default credentials: {e}")

    # v3_ Logic
    # v3_admin_config is the central registry
    ADMIN_DATASET = "v3_admin_config"

    def get_table_ref(self, project_id: str, layer: str, table_name: str):
        # Naming convention: v3_proj_{project_id}_{layer}.{table_name}
        # Sanitize UUID to remove dashes for BQ compatibility
        safe_project_id = project_id.replace("-", "_")
        dataset_id = f"v3_proj_{safe_project_id}_{layer}"
        return f"{self.client.project}.{dataset_id}.{table_name}"

    def create_dataset_if_not_exists(self, dataset_id: str, location: str = "US"):
        dataset_ref = self.client.dataset(dataset_id)
        try:
             self.client.get_dataset(dataset_ref)
             print(f"Dataset {dataset_id} already exists.")
        except Exception:
            dataset = bigquery.Dataset(dataset_ref)
            dataset.location = location
            self.client.create_dataset(dataset)
            print(f"Created dataset {dataset_id}")

    def query(self, sql: str, job_config=None):
        if not self.client:
            raise Exception("BigQuery client not initialized")
        return self.client.query(sql, job_config=job_config)


bq_client = BigQueryClient()
