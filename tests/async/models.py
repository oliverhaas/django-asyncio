from django.contrib.contenttypes.fields import GenericForeignKey, GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils import timezone


class RelatedModel(models.Model):
    simple = models.ForeignKey("SimpleModel", models.CASCADE, null=True)


class SimpleModel(models.Model):
    field = models.IntegerField()
    created = models.DateTimeField(default=timezone.now)


class ManyToManyModel(models.Model):
    simples = models.ManyToManyField("SimpleModel")


class OrderedChild(models.Model):
    parent = models.ForeignKey(SimpleModel, models.CASCADE)

    class Meta:
        order_with_respect_to = "parent"


class DBDefaultPK(models.Model):
    code = models.CharField(primary_key=True, max_length=2, db_default="en")


class DBDefaultOneToOnePK(models.Model):
    code = models.OneToOneField(
        DBDefaultPK,
        models.CASCADE,
        primary_key=True,
        default="tr",
        db_default="kr",
    )


class CascadeBase(models.Model):
    pass


class CascadeChild(CascadeBase):
    simple = models.ForeignKey(SimpleModel, models.CASCADE)
    tags = GenericRelation("Tag")


class Tag(models.Model):
    content_type = models.ForeignKey(ContentType, models.CASCADE, related_name="+")
    object_id = models.PositiveIntegerField()
    content_object = GenericForeignKey()


class RestrictedRef(models.Model):
    related = models.ForeignKey(RelatedModel, models.RESTRICT)
    simple = models.ForeignKey(SimpleModel, models.CASCADE)


class NullableRef(models.Model):
    simple = models.ForeignKey(SimpleModel, models.SET_NULL, null=True)
