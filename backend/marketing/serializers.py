from rest_framework import serializers

from loans.models import Loan

from .models import MarketingCall, Outcome


class CustomerSerializer(serializers.ModelSerializer):
    """What Marketing sees of a loan: the money and the dates, a masked number. Collections' own working fields (status, notes, promises,
    call-backs, who the account is allocated to) are left out on purpose."""

    overdue_amount = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)
    outstanding = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)
    mobile = serializers.CharField(source="masked_mobile", read_only=True)

    class Meta:
        model = Loan
        fields = ["id", "account_id", "borrower_name", "mobile", "product_code", "branch_code", "oldest_due_date", "last_repayment_date",
                  "demand_due", "fee_due", "overdue_amount", "outstanding", "closure_amount", "closure_as_on", "installment_amount", "dpd"]
        read_only_fields = fields


def call_row(c):
    return {"id": c.pk, "at": c.called_at, "agent": c.agent.name, "outcome": c.outcome, "outcome_label": c.get_outcome_display(), "note": c.note,
            "promise_date": c.promise_date, "promise_amount": c.promise_amount, "talk_seconds": c.talk_seconds,
            "account_id": c.loan.account_id, "borrower_name": c.loan.borrower_name, "loan": c.loan_id}


class OutcomeSerializer(serializers.Serializer):
    loan = serializers.IntegerField()
    outcome = serializers.ChoiceField(choices=[v for v, _ in Outcome.choices])
    note = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    promise_date = serializers.DateField(required=False, allow_null=True)
    promise_amount = serializers.DecimalField(max_digits=14, decimal_places=2, required=False, allow_null=True, min_value=1)
