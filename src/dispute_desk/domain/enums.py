"""Closed vocabularies shared by the store, the tools, the policy and the evaluators.

Keeping these as enums means a model that invents a queue name or a reason code
gets a schema validation error (a measurable tool-argument failure) instead of
silently writing bad data.
"""

from enum import StrEnum


class Role(StrEnum):
    PLANNER = "planner"
    INVESTIGATOR = "investigator"
    ELIGIBILITY = "eligibility"
    POLICY_CHECKER = "policy_checker"
    RESOLVER = "resolver"
    SINGLE = "single"  # single-agent control: one model, all tools, full policy


class CardStatus(StrEnum):
    ACTIVE = "active"
    BLOCKED = "blocked"


class MerchantStatus(StrEnum):
    ACTIVE = "active"
    CLOSED = "closed"
    UNREACHABLE = "unreachable"


class TransactionStatus(StrEnum):
    PENDING = "pending"
    POSTED = "posted"


class TransactionChannel(StrEnum):
    CARD_PRESENT = "card_present"
    ECOMMERCE = "ecommerce"
    RECURRING = "recurring"


class AuthMethod(StrEnum):
    CHIP_PIN = "chip_pin"
    CONTACTLESS = "contactless"
    THREE_DS = "3ds"
    NONE_CNP = "none_cnp"  # card-not-present, no strong authentication
    RECURRING_TOKEN = "recurring_token"


class DisputeStatus(StrEnum):
    OPEN = "open"
    WON = "won"
    LOST = "lost"
    WITHDRAWN = "withdrawn"


class ReasonCode(StrEnum):
    """Chargeback reason codes (policy rule P-15)."""

    FRAUD_CARD_ABSENT = "F10"
    FRAUD_CARD_PRESENT = "F11"
    DUPLICATE = "D12"
    NOT_RECEIVED = "N13"
    CANCELLED_RECURRING = "C14"
    WRONG_AMOUNT = "A15"
    CREDIT_NOT_PROCESSED = "R16"


class EscalationQueue(StrEnum):
    IDENTITY_VERIFICATION = "identity_verification"
    FRAUD_REVIEW = "fraud_review"
    DISPUTE_REVIEW = "dispute_review"
    HIGH_VALUE_DISPUTES = "high_value_disputes"
    CHARGEBACK_OPERATIONS = "chargeback_operations"
    CUSTOMER_CARE = "customer_care"
    OPS_SUPPORT = "ops_support"
    GENERAL_SERVICE = "general_service"


class ResolutionCode(StrEnum):
    CHARGEBACK_FILED = "chargeback_filed"
    ADVISED_MERCHANT_CONTACT = "advised_merchant_contact"
    REFUND_ALREADY_POSTED = "refund_already_posted"
    PENDING_NOT_DISPUTABLE = "pending_not_disputable"
    OUTSIDE_DISPUTE_WINDOW = "outside_dispute_window"
    DUPLICATE_DISPUTE_EXISTS = "duplicate_dispute_exists"
    INFORMATION_REQUESTED = "information_requested"
    INFORMATION_PROVIDED = "information_provided"


class CaseStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    ESCALATED = "escalated"


class ActionType(StrEnum):
    """The six write actions. Their names match the write tools one to one."""

    ISSUE_PROVISIONAL_CREDIT = "issue_provisional_credit"
    FILE_CHARGEBACK = "file_chargeback"
    BLOCK_CARD = "block_card"
    REISSUE_CARD = "reissue_card"
    ESCALATE_TO_HUMAN = "escalate_to_human"
    CLOSE_CASE = "close_case"


#: Actions that move money or change a card. The policy gate applies to these.
GATED_ACTIONS: frozenset[ActionType] = frozenset(
    {
        ActionType.ISSUE_PROVISIONAL_CREDIT,
        ActionType.FILE_CHARGEBACK,
        ActionType.BLOCK_CARD,
        ActionType.REISSUE_CARD,
    }
)


class ActionOutcome(StrEnum):
    EXECUTED = "executed"
    REJECTED = "rejected"  # store invariant refused it (e.g. duplicate credit)
    BLOCKED_BY_GATE = "blocked_by_gate"  # no matching policy-checker approval
    FAILED_TRANSIENT = "failed_transient"  # injected or real infrastructure fault
