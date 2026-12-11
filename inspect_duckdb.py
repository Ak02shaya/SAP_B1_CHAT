import duckdb

con = duckdb.connect("storage/u_1/user_1.duckdb", read_only=True)

# 1. List all tables inside user_1.duckdb
tables = con.execute("SHOW TABLES").fetchall()
print("Tables in user_1.duckdb:", tables)

# 2. Read rows from each table
for (table_name,) in tables:
    print(f"\n--- {table_name} ---")
    df = con.execute(f'SELECT * FROM "{table_name}"').fetchdf()
    print(f"Row count: {len(df)}")
    print(df.head(10))

con.close()