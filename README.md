# GAP Analysis V2 - Gen AI Data Tool

## 1. Project Overview
GAP Analysis V2 is a modern web application designed for data ingestion, transformation, and analysis using Google BigQuery and GenAI agents. It allows users to manage projects, ingest data (CSV, Parquet, External BQ), run SQL transformations, and interact with a context-aware AI chatbot to assist with data engineering tasks.

## 2. Technology Stack

### Frontend
- **Framework**: React (Vite)
- **Routing**: `react-router-dom`
- **Styling**: Bootstrap 5.3 + Custom CSS Variables (for Theming)
- **Icons**: Lucide React
- **Editor**: Monaco Editor (`@monaco-editor/react`)
- **HTTP Client**: Native `fetch`

### Backend
- **Framework**: FastAPI (Python)
- **Database**: Google BigQuery (Storage & Metadata)
- **AI/LLM**: LangChain + Google Gemini (via `langchain-google-genai`)
- **Runtime**: Python 3.10+ (Dockerized)

### Infrastructure
- **Cloud**: Google Cloud Platform (GCP)
- **Deployment**: Cloud Run (Backend), Firebase Hosting (Frontend - *Planned*)
- **Auth**: JWT (Custom implementation backed by BigQuery `users` table)

---

## 3. Directory Structure & File Explanations

### Frontend (`/frontend/src`)
*   **`main.jsx`**: Entry point. Sets up React structure.
*   **`App.jsx`**: Main Router definition. Handles Protected Routes and Layouts.
*   **`index.css`**: Global styles and **CSS Variables** definitions for Dark/Light themes.
*   **`components/`**: Reusable UI components.
    *   **`Layout.jsx`**: Wrapper for Sidebar and TopRibbon.
    *   **`Sidebar.jsx`**: Main navigation menu.
    *   **`TopRibbon.jsx`**: Top header with User Profile and Theme Toggle.
    *   **`LayerManager.jsx`**: The core workspace UI. managing Split Panes (Editor, Results, Tables, Chat).
    *   **`Chatbot.jsx`**: AI Chat interface. Handles "Magic String" parsing for editor updates.
    *   **`CSVUploadWizard.jsx`**: Multi-step wizard for CSV ingestion (Upload -> Schema -> Confirm).
    *   **`ParquetUploadWizard.jsx`**: Similar wizard for Parquet files.
    *   **`BigQueryImportWizard.jsx`**: Wizard for mounting external BQ tables.
    *   **`StatusSpinner.jsx`**: Utility for loading states.
    *   **`ResizableSplitter.jsx`**: Custom splitter for resizing Layout panes.
*   **`pages/`**: Top-level route pages.
    *   **`Login.jsx`**: Authentication page.
    *   **`Dashboard.jsx`**: Project selection and creation hub.
    *   **`Workspace.jsx`**: The main project view. Handles tab navigation (Data Sources, MDAs).
    *   **`DataSources.jsx`**: The "Source" layer management tab.
    *   **`AdminPanel.jsx`**: User and Project management (RBAC).
    *   **`AdminPanel.css`**: Styles specific to the Admin Panel.
*   **`context/`**:
    *   **`ThemeContext.jsx`**: Context provider for managing Light/Dark mode state.

### Backend (`/backend`)
*   **`main.py`**: Application Entry point. Configures CORS and includes routers.
*   **`routes.py`**: Main API endpoints (Projects, Layers, Assets).
*   **`ingestion.py`**: Dedicated endpoints for file upload and ingestion logic.
*   **`auth.py`**: Authentication logic (Login, Signup, JWT Token generation/validation).
*   **`agent.py`**: The `GAPAnalysisAgent` class. Defines Tools and System Prompt for the AI.
*   **`bigquery_client.py`**: Singleton wrapper for `google.cloud.bigquery.Client`.
*   **`init_platform.py`**: Script to initialize the Admin Dataset and Config Tables (`users`, `projects`, `resources`, `project_access`).
*   **`init_platform_v3.py`**: Updated initialization script for V3 schemas.
*   **`reset_platform_for_demo.py`**: Script to reset the environment for demo purposes (truncates tables, seeds data).
*   **`Dockerfile`**: Container definition for Cloud Run deployment.
*   **`requirements.txt`**: Python dependencies.

---

## 4. Key Implementations & Solutions

### A. Theme Implementation (Dark/Light Mode)
- **Solution**: We utilized CSS Custom Properties (Variables) defined in `index.css`.
- **Mechanism**: A `ThemeContext` toggles a `data-bs-theme` attribute on the `<html>` or `<body>` tag.
- **Variables**:
    - `--bg-dark`, `--bg-secondary` (Dark mode backgrounds).
    - `--text-primary` (Text color).
    - Components use `var(--bg-secondary)` instead of hardcoded hex codes to adapt automatically.
- **Fixes**: Addressed issues where hardcoded styles in `AdminPanel.css` and `LayerManager.jsx` (inline styles) caused invisible text in Dark Mode by enforcing variable usage.

### B. Data Ingestion & Schema Inference
- **Challenge**: BigQuery requires strict schemas, but users upload raw CSVs.
- **Solution**:
    - **Step 1**: Backend (`pd.read_csv`) infers simple types.
    - **Step 2**: Frontend Wizard displays this inferred schema for user verification.
    - **Step 3**: Validated schema is sent back to Backend `create_table_from_schema` (in `ingestion.py`).
- **Parquet**: Handled similarly but retains native types more reliably.
- **Date Handling**: Fixed JSON serialization issues for `date` and `datetime` objects during schema preview.

### C. Shared Access (RBAC)
- **Challenge**: Users could only see projects they owned (404 on shared projects).
- **Solution**:
    - Introduced a `project_access` table in BigQuery.
    - Updated `routes.py::get_project` to query via `LEFT JOIN` on `project_access`.
    - Logic: `WHERE p.owner_user_id = @me OR pa.user_id = @me`.
    - **Admin Panel**: Added UI to Grant/Revoke access by Email.

### D. BigQuery Access & Service Accounts
- **Architecture**: The application uses a **Service Account** Key (`gap-analysis-464608-....json`) for all BQ interactions.
- **Security**: The key is mounted in the container/environment (or Secret Manager in prod).
- **Client**: `bigquery_client.py` provides a globally accessible `bq_client` instance, initializing datasets (`admin_config`) lazily.

### E. AI Agent & "Magic Strings"
- **Goal**: Allow AI to update the SQL Editor.
- **Constraint**: Server cannot push to Client directly without a response.
- **Solution**: The Agent returns a special tag `[[UPDATE_SCRIPT: <SQL>]]` in its final text response. The Frontend (`Chatbot.jsx`) parses this regex and updates the Monaco Editor state.

### F. Chatbot History & Time Travel
- **Feature**: Users can "Time Travel" to previous states of the chat and code editor.
- **Mechanism**:
    - The `Chatbot.jsx` maintains a history of interactions.
    - A dropdown menu allows selecting past timestamps.
    - Selecting an entry reverts both the chat message history and the SQL Editor content to that exact point in time.

### G. Admin Demo Reset
- **Feature**: A "Reset Demo Environment" button in the Admin Panel.
- **Mechanism**:
    - Triggers the `reset_platform_for_demo.py` logic via a backend API endpoint.
    - Safely cleans up user-generated data while preserving configuration tables, ensuring a clean slate for demos without redeployment.

### H. Agent Task Management (Todo Middleware)
- **Feature**: Structure for complex, multi-step agent workflows.
- **Mechanism**:
    - The Agent is equipped with a `write_todos` tool (via custom Middleware).
    - **System Prompt Injection**: Guides the agent to break down complex user requests (like "Build a full pipeline") into trackable checklist items.
    - **Benefits**: Prevents the agent from "getting lost" in long conversations and provides users with visibility into the plan.

### I. Agent Self-Verification (Quality Assurance)
- **Feature**: Automated quality checks for generated code.
- **Mechanism**:
    - **Trigger**: When the Master Agent generates a script (detecting `[[UPDATE_SCRIPT:...]]` magic string).
    - **Verifier Node**: A secondary LLM call (`gemini-1.5-flash`) is triggered with a prompt to act as a "Senior Data Engineer QA Specialist".
    - **Process**: converting the Original Request + Generated Script -> Review Report.
    - **Output**: The "VERIFICATION REPORT" is appended to the final response, giving the user immediate feedback on whether the code meets their specific requirements before they even run it.


---

## 5. Deployment Guide

### Local Development
1. **Backend**:
    ```bash
    cd backend
    uv run uvicorn main:app --reload --port 8000
    ```
2. **Frontend**:
    ```bash
    cd frontend
    npm run dev
    ```

### Production (Cloud Run)
1. **Build**:
    ```bash
    docker build -t gcr.io/gap-analysis-464608/backend:latest ./backend
    ```
2. **Deploy**:
    ```bash
    gcloud run deploy gap-analysis-backend --image gcr.io/gap-analysis-464608/backend:latest --platform managed
    ```
3. **Frontend**: Build (`npm run build`) and deploy static assets to Firebase/GCS.

---

## 6. Implementation Plan / Roadmap Summary
- [x] **Phase 1**: Foundations (Auth, BQ Config).
- [x] **Phase 2**: Core Workspace (Ingestion, Layers, Editor).
- [x] **Phase 3**: Agent Integration (Basic SQL tools).
- [ ] **Phase 4**: Advanced Agent Logic (GDA/CDA Automated transformations).
- [ ] **Phase 5**: Full Production Release & Polish.

*Generated by Antigravity Agent on 2025-12-09.*
