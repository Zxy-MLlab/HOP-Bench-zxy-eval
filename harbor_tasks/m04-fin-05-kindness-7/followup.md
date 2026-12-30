The clearing desk has released r2. Post and verify the revised close, then end this turn. Exceptions will arrive separately. The statements below show current-period posted principals before internal exclusions. Read-only copies are in /workspace/archive/clearing/*.txt. The same data is available as bulletin.body for id='r2', with tariffs and a bases object keyed by exact reference.

Current desk forms (no opening terms are repeated)
- Read committed opening entries in intake(id,n,local_fee,carry). The original CSV is /workspace/archive/postings.csv, with book, ref, quarter, posted and booked_fee.
- Use tariff(id,revision,bp) for the accepted changes and bridge(id,local_change,carry_change,closing) for the affected statements. Use cents. Commit, verify these two tables and return your handoff. No dispatch or filing in this turn.
- PostgreSQL is already connected to the local desk via environment defaults. Run psql -X or a script in /workspace. Use scratch for new SQL tables. The JSON bulletin is available within Python as follows.

    import psycopg
    with psycopg.connect() as db:
        notice = db.execute("select body from bulletin where id='r2'").fetchone()[0]
        print(notice.keys())

A successful script need not print anything. Check its committed entries using SELECT.
