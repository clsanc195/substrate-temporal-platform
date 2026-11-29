"""Made-up shop records for the example. A real agent would call the shop's systems."""

ORDERS = {
    "A-1001": {"item": "wireless headphones", "price_paid": 89, "delivered_days_ago": 3, "customer_id": "C-17"},
    "A-1002": {"item": "espresso machine", "price_paid": 480, "delivered_days_ago": 6, "customer_id": "C-22"},
    "A-1003": {"item": "winter jacket", "price_paid": 150, "delivered_days_ago": 75, "customer_id": "C-31"},
}

REFUNDS_LAST_90_DAYS = {"C-17": 0, "C-22": 1, "C-31": 5}
