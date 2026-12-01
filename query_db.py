
import sqlite3

conn = sqlite3.connect("database/co2.db")
cursor = conn.cursor()

cursor.execute("""
    SELECT employee,
           COUNT(*) AS orders,
           SUM(quantity * unit_price) AS revenue
    FROM sales
    GROUP BY employee
    ORDER BY employee
""")

for employee, orders, revenue in cursor.fetchall():
    print(
        f"業務 {employee}："
        f"{orders} 筆，"
        f"銷售金額 {revenue:,.0f} 元"
    )

conn.close()
