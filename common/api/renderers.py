"""JSON rendering that never turns money into floats.

DRF's default encoder writes ``Decimal`` values that are not declared through a
serializer field (e.g. report dictionaries) as JSON floats, losing precision. Here every
Decimal is written as an exact string, like serializer DecimalFields do.
"""

from decimal import Decimal
from typing import Any

from rest_framework.renderers import JSONRenderer
from rest_framework.utils.encoders import JSONEncoder


class ExactDecimalEncoder(JSONEncoder):
    def default(self, obj: Any) -> Any:
        if isinstance(obj, Decimal):
            return str(obj)
        return super().default(obj)


class ExactJSONRenderer(JSONRenderer):
    encoder_class = ExactDecimalEncoder
