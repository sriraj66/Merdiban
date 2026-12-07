"""Master only: remember deletions of synced rows so counters can delete them too."""
from django.conf import settings
from django.db.models.signals import post_delete
from django.dispatch import receiver

from masters.models import SyncCounter, SyncModel


@receiver(post_delete)
def record_tombstone(sender, instance, **kwargs):
    if settings.MERDIBAN_MODE != "master" or not isinstance(instance, SyncModel):
        return
    from .models import Tombstone

    Tombstone.objects.create(model=sender._meta.model_name, obj_id=instance.pk, version=SyncCounter.next())
