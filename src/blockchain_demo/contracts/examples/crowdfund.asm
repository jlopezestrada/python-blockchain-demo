; CROWDFUND - all or nothing fundraising
;
; People contribute coins to a project. If the goal is reached the owner gets
; everything; if it is not reached before the deadline, everybody takes their own
; coins back. On a website you trust the operator to do this. Here nobody needs to
; be trusted, because the coins belong to the contract and these are its only exits.
;
; Methods
;   init(goal, deadline)       the owner, who deployed the contract, starts the campaign
;   contribute()  + coins      add coins, before the block at height `deadline`
;   claim()                    the owner takes the coins once the goal is reached
;   refund()                   contributors take their coins back, from the block at
;                              height `deadline` on, when the goal was not reached
;   owner() goal() deadline() raised() status()    read the campaign
;   contribution_of(address)   coins contributed by an address and not refunded
;
; Storage
;   "status"                   "open", then "claimed" (missing before `init`)
;   "goal" "deadline"          the terms, which never change
;   "raised"                   sum of all the contributions, refunded ones included
;   "contribution:<address>"   coins that address can get back
;
; Why nobody can take coins that are not theirs
;   After the deadline `raised` cannot change any more. `claim` needs it to be at
;   least the goal and `refund` needs it to be below, so only one of the two is ever
;   possible. `claim` works once, because it changes the status, and `refund` works
;   once per contributor, because it deletes the contribution.
;
; Things to know
;   * CONTRIBUTORS MUST READ `owner`, `goal` AND `deadline` BEFORE PAYING: the owner
;     is who will get the coins, and coins cannot be taken back before the deadline,
;     however far away it is.
;   * Once the goal is reached, the coins wait for the owner, for as long as it
;     takes. If the owner has lost their key, they stay here for ever.
;   * The owner can contribute the missing part to reach the goal and claim it all.
;     "The goal was reached" does not prove that many people liked the project.
;   * A contract can store 1024 keys, hence 1020 contributors. Later ones are refused,
;     and somebody could take all the places with tiny contributions to make the
;     campaign fail. `claim` and `refund` need no new key, so they always work.
;   * Deploy it with amount 0: coins attached to the deployment do not count as a
;     contribution and are locked for ever.

.name "crowdfund"

    ARG 0
    PUSH "contribute"
    EQ
    JUMPI contribute

    ; Every other method refuses coins, which would be locked otherwise.
    VALUE
    NOT
    ASSERT "this method does not accept coins"

    ARG 0
    PUSH "init"
    EQ
    JUMPI init
    ARG 0
    PUSH "claim"
    EQ
    JUMPI claim
    ARG 0
    PUSH "refund"
    EQ
    JUMPI refund
    ARG 0
    PUSH "contribution_of"
    EQ
    JUMPI contribution_of
    ARG 0
    PUSH "owner"
    EQ
    JUMPI owner
    ARG 0
    PUSH "goal"
    EQ
    JUMPI read_field
    ARG 0
    PUSH "deadline"
    EQ
    JUMPI read_field
    ARG 0
    PUSH "raised"
    EQ
    JUMPI read_field
    ARG 0
    PUSH "status"
    EQ
    JUMPI read_field
    REVERT "unknown method"

; --- init(goal, deadline) ----------------------------------------------------------

init:
    CALLER                  ; Deploying runs no code, so the terms are set by a call
    CREATOR                 ; that comes later. Without this check, anybody could be
    EQ                      ; faster than the owner and choose other terms.
    ASSERT "only the owner can start the campaign"
    PUSH "status"
    SLOAD
    PUSH 0
    EQ
    ASSERT "the campaign has already started"
    ARG 1
    PUSH 0
    GT
    ASSERT "the goal must be positive"
    ARG 2
    HEIGHT
    GT
    ASSERT "the deadline must be a later block"

    ARG 1
    PUSH "goal"
    SSTORE
    ARG 2
    PUSH "deadline"
    SSTORE
    PUSH "open"
    PUSH "status"
    SSTORE
    STOP

; --- contribute() + coins ----------------------------------------------------------

contribute:
    PUSH "status"
    SLOAD
    PUSH "open"
    EQ
    ASSERT "the campaign is not open"       ; coins sent after `claim` would be stuck
    HEIGHT
    PUSH "deadline"
    SLOAD
    LT
    ASSERT "the campaign is over"
    VALUE
    PUSH 0
    GT
    ASSERT "send some coins"

    PUSH "raised"
    SLOAD
    VALUE
    ADD
    PUSH "raised"
    SSTORE

    PUSH "contribution:"
    CALLER
    CONCAT
    SLOAD
    VALUE
    ADD                     ; stack: everything the caller has contributed
    PUSH "contribution:"
    CALLER
    CONCAT
    SSTORE

    VALUE
    LOG "contributed"
    STOP

; --- claim() -----------------------------------------------------------------------

claim:
    CALLER
    CREATOR
    EQ
    ASSERT "only the owner can claim"
    PUSH "status"
    SLOAD
    PUSH 0
    NE
    ASSERT "the campaign has not started"
    PUSH "status"
    SLOAD
    PUSH "open"
    EQ
    ASSERT "the coins have already been claimed"
    PUSH "raised"
    SLOAD
    PUSH "goal"
    SLOAD
    GE
    ASSERT "the goal has not been reached"

    ; First write down that the coins are gone, then pay. The order makes no
    ; difference here, but on chains where the recipient can be a contract that calls
    ; back before the first call has ended, the opposite order has cost millions.
    PUSH "claimed"
    PUSH "status"
    SSTORE
    PUSH "raised"
    SLOAD
    LOG "claimed"
    CREATOR
    PUSH "raised"
    SLOAD
    TRANSFER
    STOP

; --- refund() ----------------------------------------------------------------------

refund:
    PUSH "status"
    SLOAD
    PUSH 0
    NE
    ASSERT "the campaign has not started"
    PUSH "raised"
    SLOAD
    PUSH "goal"
    SLOAD
    LT
    ASSERT "the goal was reached"
    HEIGHT
    PUSH "deadline"
    SLOAD
    GE
    ASSERT "the campaign is not over yet"

    PUSH "contribution:"
    CALLER
    CONCAT
    SLOAD                   ; stack: contribution
    DUP 0
    ASSERT "nothing to refund"
    PUSH 0
    PUSH "contribution:"
    CALLER
    CONCAT
    SSTORE                  ; stack: contribution   (and the key is deleted)
    DUP 0
    LOG "refunded"
    CALLER                  ; stack: contribution caller
    SWAP 1                  ; stack: caller contribution
    TRANSFER
    STOP

; --- Reading -----------------------------------------------------------------------

contribution_of:
    PUSH "contribution:"
    ARG 1
    CONCAT
    SLOAD
    RETURN

owner:
    CREATOR
    RETURN

; These methods have the same name as the key they are stored under.
read_field:
    ARG 0
    SLOAD
    RETURN
