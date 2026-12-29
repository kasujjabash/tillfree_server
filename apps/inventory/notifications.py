from common.notifications import ChannelTemplate, NotificationCategory

CATEGORIES = [
    NotificationCategory(
        key="inventory.stock_alert",
        description="Daily summary of low, expiring and expired stock",
        variables=("organisation_name", "low_count", "expiring_count", "expired_count"),
        templates={
            "in_app": ChannelTemplate(
                "Stock needs attention",
                "{{ low_count }} low, {{ expiring_count }} expiring soon, "
                "{{ expired_count }} expired.",
            ),
            "email": ChannelTemplate(
                "Stock alert for {{ organisation_name }}",
                "Hello,\n\nToday's stock check for {{ organisation_name }}:\n\n"
                "- Low stock: {{ low_count }} products\n"
                "- Expiring within 90 days: {{ expiring_count }} batches\n"
                "- Expired but still on the shelf: {{ expired_count }} batches\n\n"
                "Open Tillfree to review them.",
            ),
        },
    ),
]
