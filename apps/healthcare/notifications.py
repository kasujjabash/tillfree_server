from common.notifications import ChannelTemplate, NotificationCategory

# Messages never name the patient or say why they are coming.
CATEGORIES = [
    NotificationCategory(
        key="healthcare.appointment_assigned",
        description="An appointment was booked with you",
        variables=("starts_at", "branch_name", "organisation_name"),
        templates={
            "in_app": ChannelTemplate(
                "New appointment", "You have an appointment on {{ starts_at }} ({{ branch_name }})."
            ),
            "email": ChannelTemplate(
                "New appointment on {{ starts_at }}",
                "Hello,\n\nYou have a new appointment on {{ starts_at }} at {{ branch_name }}, "
                "{{ organisation_name }}.\n\nOpen Tillfree to see the details.",
            ),
            "sms": ChannelTemplate("", "Tillfree: you have a new appointment on {{ starts_at }}."),
        },
    ),
]
