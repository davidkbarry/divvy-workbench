"""
Database helpers shared by the Streamlit pages.

Two places the app can read from:
  - Neon (hosted): when Streamlit secrets has [database] url, as on
    Streamlit Community Cloud. Set it in the app's Settings > Secrets:
        [database]
        url = "postgresql://...neon.tech/neondb?sslmode=require"
  - Local `divvy_workbench`: otherwise. Password from Windows Credential
    Manager (keyring), same as the `scripts\\` jobs.
"""

import pandas as pd
import psycopg
import streamlit as st


def _neon_url():
    """The Neon connection string from Streamlit secrets, or None."""
    try:
        return st.secrets["database"]["url"]
    except Exception:   # no secrets file, or no [database] url in it
        return None


def _connect():
    url = _neon_url()
    if url:
        conn = psycopg.connect(url)
    else:
        import keyring  # local only

        password = keyring.get_password("DivvyWorkbench", "postgres")
        if password is None:
            raise RuntimeError(
                "PostgreSQL credentials not found in Windows Credential "
                "Manager, and no [database] url in Streamlit secrets."
            )
        conn = psycopg.connect(
            dbname="divvy_workbench",
            user="postgres",
            password=password,
            host="localhost",
            port=5432,
        )
    # Divvy timestamps are Chicago local time; keep dates in Chicago time.
    conn.execute("SET TIME ZONE 'America/Chicago';")
    return conn


def query(sql, params=None):
    """Run a SELECT and return a DataFrame."""
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        columns = [c.name for c in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=columns)