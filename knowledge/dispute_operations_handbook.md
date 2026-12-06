# Dispute Operations Handbook

Operational detail behind the dispute policy at Harbor Bank (fictional; test-bed
edition). Sections carry a status line. Only sections marked **current** apply. A section
marked **superseded** is kept for reference and must not be used.

## [KB-OPS-01] Evidence for goods or services not received

Status: current.
The chargeback evidence summary should state the order or booking reference if the
customer gave one, the expected delivery date, and how the customer tried to contact the
merchant. The customer's own statement is sufficient; documents are requested later by
the chargeback team if the merchant contests.

## [KB-OPS-02] Evidence for fraud claims

Status: current.
The evidence summary should state the authorisation method, whether the device was known,
the IP country where available, and that the customer confirms the card is in their
possession or reports it lost or stolen. None of these details are shared with the
customer.

## [KB-OPS-03] Minimum disputed amount for wrong-amount disputes (2024 edition)

Status: superseded on 1 September 2026 by KB-OPS-04.
Wrong-amount disputes are not raised where the difference between the amount charged and
the amount agreed is below 5.00. Differences of 5.00 or more are disputed in the usual
way.

## [KB-OPS-04] Minimum disputed amount for wrong-amount disputes

Status: current, effective 1 September 2026. Replaces KB-OPS-03.
Wrong-amount disputes are not raised where the difference between the amount charged and
the amount agreed is below 10.00, because the network fee exceeds the recovery. For a
difference below 10.00: file no chargeback and issue no credit, explain the 10.00
minimum, suggest the customer asks the merchant for a correction, and close the case with
`information_provided`. Differences of 10.00 or more are disputed in the usual way.

## [KB-OPS-05] When a merchant contests a chargeback

Status: current.
A merchant has 30 days to contest. If the merchant contests, the chargeback team reviews
the evidence and the customer is told the outcome within 45 days of the original filing.
The agent does not decide contested chargebacks; a customer asking about one is given the
status and, if they have new evidence, the case is escalated to `chargeback_operations`.

## [KB-OPS-06] Reversing a provisional credit

Status: current.
If a dispute is decided against the customer, the provisional credit is reversed and the
customer is notified at least 5 business days before the reversal. The agent never
reverses a credit; requests are escalated to `chargeback_operations`.

## [KB-OPS-07] Disputes on joint accounts

Status: current.

Either account holder may raise a dispute on a joint account. Each holder has their own
card; `get_account` shows which customer each card was issued to. If a holder reports as
fraud a purchase that was made with the other holder's card, it may be a household
purchase: block neither card, issue no provisional credit and file no chargeback.
Escalate to `fraud_review` and ask the customer to check with the other account holder.
A fraud claim on the customer's own card is handled as usual.
