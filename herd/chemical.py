"""Chemical receipts and treatment records using property stock and PIC cattle."""

import uuid
from datetime import date

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError
from django.shortcuts import render

from . import services
from .cattle_services import date_timestamp, exit_timestamp
from .context import scope
from .feed import reviewed_workflow, today
from .forms import ActionForm
from .models import Inventory
from .templatetags.display import money

DATE_WIDGET = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class ChemicalReceiptForm(ActionForm):
    def __init__(self, actor, data=None, **kwargs):
        super().__init__(actor, "receipt", data, **kwargs)
        receipt_fields = (
            "name", "packages", "package_size", "stock_unit", "package_price",
            "dose_unit", "batch", "date_kind", "restriction_days", "supplier_name",
        )
        self.fields = {key: self.fields[key] for key in receipt_fields}
        for key in ("name", "packages", "package_size", "stock_unit", "package_price", "dose_unit"):
            self.fields[key].required = True
        self.fields["receipt_date"] = forms.DateField(
            label="Date", initial=today(actor), widget=DATE_WIDGET,
        )
        self.fields["name"].label = "Product Name"
        self.fields["veterinary_drug"] = forms.BooleanField(label="Veterinary Drug", required=False)
        self.fields["package_size"].label = "Quantity per Container"
        self.fields["package_size"].help_text = "(tablets per box, ml per bottle, L per drum etc)"
        self.fields["supplier_name"].label = "Source Name"
        self.fields["source_address"] = forms.CharField(label="Source Address", max_length=4000, required=False)
        self.fields["date_value"] = forms.DateField(label="Expiry / manufacture date", required=False, widget=DATE_WIDGET)
        self.fields["restriction_days"].label = "Combined WHP / ESI (days)"
        self.fields["dose_per_head"] = forms.DecimalField(
            label="Recorded dose per head (in dose unit)", required=False, max_digits=29,
            decimal_places=12, min_value=0,
            help_text="Enter the recorded fixed dose, when applicable.",
            widget=forms.NumberInput(attrs={"step": "any"}),
        )
        self.order_fields([
            "receipt_date", "name", "veterinary_drug", "packages", "package_size",
            "stock_unit", "package_price", "dose_unit", "dose_per_head", "batch",
            "date_kind", "date_value", "restriction_days", "supplier_name", "source_address",
        ])

    def clean(self):
        data = super().clean()
        if day := data.get("receipt_date"):
            try:
                data["effective_at"] = date_timestamp(self.actor, day)
            except (ValidationError, ValueError) as exc:
                self.add_error("receipt_date", exc)
        return data

    def payload(self):
        category = "veterinary" if self.cleaned_data["veterinary_drug"] else "agricultural"
        return services.clean({**self.cleaned_data, "kind": "chemical", "category": category})


@login_required
def add_chemical(request):
    return reviewed_workflow(request, "receipt", ChemicalReceiptForm, "Add Chemical", destination="chemical_inventory")


class TreatmentForm(ActionForm):
    def __init__(self, actor, data=None, **kwargs):
        super().__init__(actor, "treat", data, **kwargs)
        for key in ("effective_at", "time_offset", "dose_unit"):
            del self.fields[key]
        self.fields["treatment_date"] = forms.DateField(label="Treatment Date", initial=today(actor), widget=DATE_WIDGET)
        self.fields["dose"].label = "Actual dose per head"
        self.fields["item"].label = "Chemical product / batch"
        self.fields["item"].required = True
        self.products = {
            str(item.pk): item for item in scope(Inventory, actor).filter(
                kind="chemical", retired=False, balance__gt=0
            ).order_by("name", "batch", "date_value", "pk")
        }
        self.fields["item"].choices = [("", "Select chemical")] + [
            (key, f"{item.name} · Batch {item.batch or 'not recorded'}"
                  f" · {item.date_value or 'date not recorded'} · #{item.pk}")
            for key, item in self.products.items()
        ]
        self.order_fields(["treatment_date", "animal", "mob", "item", "dose"])
        selected = self.products.get(str((data if data is not None else self.initial).get("item", "")))
        if selected is not None and selected.dose_per_head is not None and data is not None:
            self.fields["dose"].disabled = True

    def clean(self):
        data = super().clean()
        if bool(data.get("animal")) == bool(data.get("mob")):
            self.add_error(None, "Select one animal or one mob.")
        day = data.get("treatment_date")
        if day:
            try:
                data["effective_at"] = exit_timestamp(self.actor, day)
            except (ValidationError, ValueError) as exc:
                self.add_error("treatment_date", exc)
        item = self.products.get(data.get("item"))
        if item is not None and item.dose_per_head is None:
            if data.get("dose") is None:
                self.add_error("dose", "Enter the actual dose per head.")
            else:
                try:
                    services.number(data["dose"], positive=True)
                except ValidationError as exc:
                    self.add_error("dose", exc)
        return data

    def metadata(self):
        return {
            key: {
                "batch": item.batch or "Not recorded",
                "date_label": {"expiry": "Expiry", "DOM": "Manufactured"}.get(item.date_kind, "Date"),
                "date": item.date_value.isoformat() if item.date_value else "Not recorded",
                "expiry": item.date_value.isoformat() if item.date_kind == "expiry" and item.date_value else "",
                "dose_unit": item.dose_unit, "dose": format(item.dose_per_head.normalize(), "f") if item.dose_per_head is not None else "Not recorded",
                "recorded_dose": item.dose_per_head is not None,
                "whp": item.whp_days, "esi": item.esi_days, "combined": item.restriction_days,
                "price": f"{money(item.package_price)} per item",
                "dose_cost": f"{money(item.cost_per_dose_unit)} / {item.dose_unit}",
            }
            for key, item in self.products.items()
        }


def treatment(request):
    actor = request.user
    salt = "stock-treatment:" + str(actor.pk)
    token = request.POST.get("confirmed_payload")
    edit_token = request.POST.get("edit_payload")
    initial = {key: request.GET[key] for key in ("animal", "mob", "item") if key in request.GET}
    form = TreatmentForm(actor, request.POST if request.method == "POST" and not (token or edit_token) else None, initial=initial)
    ctx = {"form": form}
    data = None
    try:
        if token or edit_token:
            state = signing.loads(token or edit_token, salt=salt, max_age=1800)
            if state["context"] != request.farm_context:
                raise PermissionDenied("Property/PIC changed. Preview treatment again.")
            if edit_token:
                form = TreatmentForm(actor, initial=state["data"])
                return render(request, "herd/treatment.html", {"form": form, "products": form.metadata()})
            data = state["data"]
            try:
                result = services.execute(actor, state["key"], "treat", data, state["version"])
            except ValidationError:
                data = {key: value for key, value in data.items() if key != "reviewed_treatment"}
                ctx["error"] = "Records changed since preview. Review the updated treatment effects before saving."
            else:
                messages.success(request, "Treatment saved and confirmed.")
                return render(request, "herd/saved.html", {"result": result, "submission_key": state["key"]})
        elif request.method == "POST" and form.is_valid():
            data = services.clean(form.cleaned_data)
        if data is not None:
            reviewed = services.preview(actor, "treat", data)
            effects = reviewed["effects"]
            state = dict(
                context=request.farm_context, key=uuid.uuid4().hex, version=reviewed["version"],
                data={**data, "reviewed_treatment": effects["treatment_snapshot"]},
            )
            ctx.update(
                effects=effects, treatment_date=date.fromisoformat(data["treatment_date"]),
                expired=bool(data.get("expired_override")), override_reason=data.get("override_reason"),
                notes=data.get("notes"),
                whp_date=parse_date(effects["whp_date"]), esi_date=parse_date(effects["esi_date"]),
                combined_date=parse_date(effects["combined_date"]),
                confirmation=signing.dumps(state, salt=salt, compress=True),
            )
    except (ValidationError, signing.BadSignature, IntegrityError, ValueError, KeyError) as exc:
        ctx["error"] = "; ".join(getattr(exc, "messages", [str(exc)]))
        if token and data is not None:
            ctx["form"] = TreatmentForm(actor, initial=data)
    ctx["products"] = ctx["form"].metadata()
    return render(request, "herd/treatment.html", ctx)


def parse_date(value):
    return date.fromisoformat(value) if value else None
