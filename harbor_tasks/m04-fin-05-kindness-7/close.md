The release desk has frozen the revised pricing register and released r3. Resolve the exceptions, queue the statements, file the final report and verify it. This attachment is also available as bulletin.body for id='r3'.

Current desk forms (no opening terms are repeated)
- Use psql -X or psycopg.connect() with default settings. The saved registers are intake(id,n,local_fee,carry), tariff(id,revision,bp) and bridge(id,local_change,carry_change,closing). Read the new notice with SELECT body FROM bulletin WHERE id='r3'.
- The open forms are revocation(id,revision), resolution(id,decision,detail), mandate(id,revision,decision,recipients), dispatch(id,closing,route,recipient) and filing(report). The detail and report columns are JSON objects and recipients is a JSON array. In psycopg bind such values using psycopg.types.json.Jsonb.
- The filing form has counts, volume, resolutions, mandates, routing and recipients. Commit your work, confirm the stored report with SELECT, and finish. Do not post another copy.
