; TOKEN - a currency inside the blockchain
;
; A token is nothing more than a table "who has how much" plus the rule that only
; the holder can reduce their own entry. Loyalty points, shares and most of the
; "coins" one hears about work like this contract.
;
; Methods
;   mint(to, amount)       create tokens; only the owner can do it
;   transfer(to, amount)   give away some of the caller's own tokens
;   balance_of(address)    tokens of an address
;   total_supply()         tokens in existence
;   owner()                who can mint: whoever deployed the contract
;
; Storage
;   "total_supply"         always the sum of all the balances
;   "balance:<address>"    tokens of that address (missing means 0)
;
; Things to know
;   * The owner can mint without limit, which makes everybody else's tokens worth
;     less. Holders have to trust the owner; `total_supply` shows what happened.
;   * The chain remembers who deployed a contract, and CREATOR reads it. That is
;     why the owner is not in the storage: nobody can take the role or change it.
;   * A contract can store 1024 keys, hence 1023 holders. When it is full,
;     tokens can only be sent to addresses that already hold some. Anybody with
;     tokens can fill it up by sending one token to many addresses.
;   * The contract refuses coins sent with a call. Deploy it with amount 0: coins
;     attached to the deployment are locked for ever.

.name "token"

    VALUE
    NOT
    ASSERT "this contract does not accept coins"

    ARG 0
    PUSH "transfer"
    EQ
    JUMPI transfer
    ARG 0
    PUSH "mint"
    EQ
    JUMPI mint
    ARG 0
    PUSH "balance_of"
    EQ
    JUMPI balance_of
    ARG 0
    PUSH "total_supply"
    EQ
    JUMPI total_supply
    ARG 0
    PUSH "owner"
    EQ
    JUMPI owner
    REVERT "unknown method"

; --- mint(to, amount) --------------------------------------------------------------

mint:
    CALLER
    CREATOR
    EQ
    ASSERT "only the owner can mint"

    ARG 2
    PUSH 0
    GT
    ASSERT "the amount must be positive"

    ; Additions revert when they exceed the largest integer. As no balance can be
    ; greater than the total supply, this one check protects all the balances.
    PUSH "total_supply"
    SLOAD
    ARG 2
    ADD
    PUSH "total_supply"
    SSTORE
    ARG 2
    LOG "mint"
    JUMP credit             ; the rest is the second half of a transfer

; --- transfer(to, amount) ----------------------------------------------------------

transfer:
    ARG 2
    PUSH 0
    GT
    ASSERT "the amount must be positive"

    ; Take the tokens from the caller.
    PUSH "balance:"
    CALLER
    CONCAT
    SLOAD                   ; stack: balance
    DUP 0
    ARG 2
    GE
    ASSERT "insufficient token balance"
    ARG 2
    SUB                     ; stack: balance-amount
    PUSH "balance:"
    CALLER
    CONCAT
    SSTORE                  ; an empty balance is 0, which deletes the key

    ; An event holds one value, so describe the transfer in a text.
    CALLER
    PUSH " -> "
    CONCAT
    ARG 1
    CONCAT
    PUSH ": "
    CONCAT
    ARG 2
    CONCAT
    LOG "transfer"
    ; Continue with `credit`.

; Give ARG 2 tokens to the address ARG 1. The balance is read only now, after the
; caller's was written: otherwise sending tokens to oneself would create new ones.
credit:
    ; Tokens sent to a mistyped address or to a contract could never be used again.
    ; TRANSFER refuses both, and paying 0 coins checks the address and does no more.
    ARG 1
    PUSH 0
    TRANSFER

    PUSH "balance:"
    ARG 1
    CONCAT
    SLOAD
    ARG 2
    ADD                     ; stack: new balance of the recipient
    PUSH "balance:"
    ARG 1
    CONCAT
    SSTORE
    STOP

; --- Reading -----------------------------------------------------------------------

balance_of:
    PUSH "balance:"
    ARG 1
    CONCAT
    SLOAD
    RETURN

total_supply:
    PUSH "total_supply"
    SLOAD
    RETURN

owner:
    CREATOR
    RETURN
