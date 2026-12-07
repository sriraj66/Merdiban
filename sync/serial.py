"""Turn model rows into JSON and back. Same models on both sides, so a row is just its fields."""
import datetime as dt
import uuid
from decimal import Decimal

from django.db import models


def _jsonable(value):
    if isinstance(value, (uuid.UUID, Decimal)):
        return str(value)
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    return value


def row(obj: models.Model, extra: dict | None = None) -> dict:
    data = {f.attname: _jsonable(getattr(obj, f.attname)) for f in obj._meta.concrete_fields}
    if extra:
        data.update(extra)
    return data


def upsert(model: type[models.Model], data: dict) -> models.Model:
    data = dict(data)
    names = {f.attname: f for f in model._meta.concrete_fields}
    values = {}
    for key, val in data.items():
        f = names.get(key)
        if f is None:
            continue
        if val is not None:
            if isinstance(f, models.DateTimeField):
                val = dt.datetime.fromisoformat(val)
            elif isinstance(f, models.DateField):
                val = dt.date.fromisoformat(val)
        values[key] = val
    pk = values.pop("id")
    obj = model(id=pk, **values)
    # A UUID pk has a default, so Django would INSERT a "new" instance without trying UPDATE.
    # Tell it whether the row exists so a second pull updates instead of failing.
    obj._state.adding = not model.objects.filter(pk=pk).exists()
    obj.save(keep_version=True) if hasattr(obj, "version") else obj.save()
    return obj
