"""
embed_complaints.py

Populates problem_detail_embeddings, the small table that
search_complaints_by_meaning() (in nyc311_mcp_server.py) runs its
nearest-neighbor search against.

staging_311 has millions of rows but only a few hundred distinct
problem_detail values (e.g. "Loud Music/Party"), so this embeds each
distinct value once instead of every row -- 499 originally, 907 after the
2026 extension.

Data comes from staging_311.problem_detail, sourced from NYC Open Data's
311 Service Requests dataset. Nothing simulated.

Needs the pgvector extension (see schema.sql) -- register_vector() below
is what lets a numpy array get inserted straight into a VECTOR(384) column.

Safe to re-run: ON CONFLICT DO NOTHING skips anything already embedded, so
running it again after a data update only embeds the new descriptions.

Run with:
    python embed_complaints.py
"""
import psycopg2
from pgvector.psycopg2 import register_vector
from sentence_transformers import SentenceTransformer

# grab every distinct complaint description -- ON CONFLICT below is what
# makes re-running this cheap, not this query
conn = psycopg2.connect(
    dbname="nyc311", user="postgres", password=" ",
    host="localhost", port=5432
)
register_vector(conn)
cur = conn.cursor()

cur.execute("SELECT DISTINCT problem_detail FROM staging_311 WHERE problem_detail IS NOT NULL;")
descriptions = [row[0] for row in cur.fetchall()]
print(f"Embedding {len(descriptions)} distinct descriptions...")

# 2. Load the model and embed all of them at once
model = SentenceTransformer("all-MiniLM-L6-v2")  # 384-dimensional, small, fast on CPU
embeddings = model.encode(descriptions, show_progress_bar=True)

# 3. Insert each description + its vector
for desc, vec in zip(descriptions, embeddings):
    cur.execute(
        "INSERT INTO problem_detail_embeddings (problem_detail, embedding) VALUES (%s, %s) "
        "ON CONFLICT (problem_detail) DO NOTHING;",
        (desc, vec)
    )

conn.commit()
print("Done.")
cur.close()
conn.close()