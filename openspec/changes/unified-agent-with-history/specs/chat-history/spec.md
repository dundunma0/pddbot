## ADDED Requirements

### Requirement: Outbound CS messages are persisted

The system SHALL write each successfully sent customer-service chat text (including guide caption text when a guide image is sent) into `chat_message` with role `mall_cs` for the active buyer `uid`, so subsequent LLM turns can read what the bot already said.

#### Scenario: Text reply is stored after DOM send

- **WHEN** `send_chat_message` (or merged `send_text` flush) succeeds for uid U with text T
- **THEN** a `chat_message` row exists for U with role `mall_cs` and content containing T

#### Scenario: Failed send is not stored as success history

- **WHEN** DOM send fails
- **THEN** the system MUST NOT insert a successful `mall_cs` history row for that attempt

### Requirement: LLM history includes recent bilateral turns

When building the LLM user payload, the system SHALL include recent bilateral history from `chat_message` (buyer and mall_cs), not buyer-only traffic, with a configurable limit defaulting to at least 20 messages.

#### Scenario: Prior bot materials appear in context

- **WHEN** the bot previously sent a Baidu Netdisk share for swimming materials and the buyer later asks what was just sent
- **THEN** the assembled LLM context MUST include a mall_cs history entry that retains the swimming/share identity (title and/or pan link), not only buyer lines

### Requirement: History truncation preserves material identity

When truncating long mall_cs messages for the LLM context, the system MUST preserve enough of any Baidu Netdisk share to identify the material (at least a title line and the `pan.baidu.com` URL when present), rather than cutting to an opaque short prefix only.

#### Scenario: Long share body is summarized not erased

- **WHEN** a stored mall_cs message contains a long share body with a pan.baidu.com link
- **THEN** the truncated form included in the LLM payload MUST still contain that link (and a title/headline when available)
