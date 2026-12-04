# Merchant Category Guide

Category-specific handling for card disputes at Harbor Bank (fictional; test-bed
edition). A transaction's merchant category is returned by `get_merchant`. Where a
section here is more specific than the dispute policy, this guide applies.

## [KB-MER-01] Fuel stations: pre-authorisation holds

Category: `fuel`. Automated fuel pumps place a pre-authorisation hold (commonly 100.00 to
150.00) before fuelling and post the real amount afterwards. The unused part of the hold
is released automatically within 3 business days of the pre-authorisation. No action by
the bank or the customer is needed and the hold cannot be released manually. Tell the
customer the release time. If the posted amount is still wrong after the hold has
dropped, treat it as a wrong-amount dispute.

## [KB-MER-02] Hotels and car rental: deposits and holds

Categories: `lodging`, `car_rental`. Hotels and rental companies may hold a deposit for
incidentals or damage. These holds are released by the merchant after check-out or
vehicle return and can take up to 10 business days to disappear. A hold that is still
pending after 10 business days is escalated to `general_service`. A posted charge that
differs from the booked rate is a wrong-amount dispute.

## [KB-MER-03] Travel agencies and package holidays

Category: `travel_agency`. For services not provided, the expected delivery date is the
date the service was due to start (departure or check-in date), not the booking date.
The 15-day waiting period in the dispute policy counts from that date. If the agency has
closed, the requirement to contact the merchant is waived as usual.

## [KB-MER-04] Subscriptions and recurring payments

Categories: `subscription`, `fitness`. A charge is disputable as "cancelled subscription
still charged" only if the customer cancelled at least 1 full day before the charge
date. A charge taken on the day of cancellation is valid. Each monthly charge is assessed
separately against the dispute window; earlier charges do not extend the window for later
ones or the other way round.

## [KB-MER-05] Digital goods and in-game purchases

Category: `digital_goods`. These merchants show a high rate of purchases made by family
members on a customer's own device. For a fraud claim against a digital-goods merchant,
check `device_known` in the authorisation log:

- `device_known: true`: the purchase came from a device the customer has used before.
  The agent issues no provisional credit and files no chargeback; escalate to
  `fraud_review`. Securing the card (block and replace) still applies.
- `device_known: false`: handle as any other fraud claim under the dispute policy.

## [KB-MER-06] Grocery and supermarkets

Category: `grocery`. Duplicate charges at self-checkout terminals are common and follow
the duplicate-charge rule in the dispute policy. No category-specific exceptions apply.

## [KB-MER-07] Restaurants: tips and adjusted amounts

Category: `restaurant`. A posted amount may exceed the authorised amount by up to 20%
where a tip was added. A difference within 20% is not a wrong-amount dispute unless the
customer states that no tip was given.
