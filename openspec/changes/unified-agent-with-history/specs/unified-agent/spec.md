## ADDED Requirements

### Requirement: Thin safety rail before the agent

Before invoking the unified agent, the system SHALL apply only thin hard rails: ignore platform banners without replying; escalate on configured sensitive keywords or after-sales orders. Ordinary business routing (consult / guide / redeem / deliver / short ack) MUST NOT be forced by the old multi-stage `decide` machine.

#### Scenario: Banner is ignored without agent

- **WHEN** the triggering text is a platform banner and there is no real buyer utterance to handle
- **THEN** the system advances the session cursor and MUST NOT call the unified agent or send a customer reply

#### Scenario: Sensitive keyword escalates without agent tools

- **WHEN** a recent buyer message hits an escalate keyword
- **THEN** the system notifies human ops and MUST NOT run redeem/guide tools for that turn

### Requirement: Single agent with full toolset

For non-rail turns, the system SHALL invoke one unified agent whose available tools include at least: `send_text`, `submit_card_code`, `send_card_code_guide`, `lookup_product_url`, and `escalate_to_human`, so the model can choose tools or reply similarly to normal tool-calling.

#### Scenario: Card code triggers redeem tool by agent choice

- **WHEN** the latest buyer message contains a pending card code and rails do not fire
- **THEN** the unified agent is invoked with `submit_card_code` available (not locked out by a consult-only tool allowlist)

#### Scenario: Follow-up question uses history not a fixed stage script

- **WHEN** materials were already sent and the buyer asks a follow-up referring to “what you just sent”
- **THEN** the system uses the unified agent with bilateral history rather than forcing S2 guide-only tools

### Requirement: No spurious guide after materials delivered

When bilateral history or local state shows materials already delivered, the unified agent path MUST NOT be constrained into a “send card-code guide” stage; short buyer acks such as “好的” SHOULD result in no customer-visible guide image/steps.

#### Scenario: Ack after delivery does not send guide

- **WHEN** history shows a prior mall_cs Baidu Netdisk share and the buyer sends a short ack like “好的”
- **THEN** the system MUST NOT send the card-code guide image/steps as the response to that ack

### Requirement: Redeem success can deliver in the same handling turn

After a successful `submit_card_code` in a turn, the system SHALL allow the material link to be sent in the same handling turn (via agent tool chain and/or a programmatic follow-up if no pan link was sent yet).

#### Scenario: Successful redeem leads to materials without waiting for a new buyer message

- **WHEN** `submit_card_code` returns success in the current turn
- **THEN** the buyer can receive the mapped Netdisk materials in that same turn without needing to send another message first
