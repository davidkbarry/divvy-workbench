import getpass
import psycopg


# Ask for the PostgreSQL password without displaying it.
password = getpass.getpass("PostgreSQL password: ")

try:
    # Connect to our local database.
    with psycopg.connect(
        dbname="divvy_workbench",
        user="postgres",
        password=password,
        host="localhost",
        port=5432,
    ) as conn:

        # Execute our first SQL query from Python.
        with conn.cursor() as cur:
            cur.execute("""
                SELECT
                    current_database(),
                    current_user,
                    version();
            """)

            result = cur.fetchone()

    print("\nSuccessfully connected to PostgreSQL!")
    print(f"Database: {result[0]}")
    print(f"User: {result[1]}")
    print(f"Version: {result[2]}")

except psycopg.OperationalError as error:
    print(f"\nDatabase connection failed: {error}")