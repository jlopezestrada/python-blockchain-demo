; TOKEN - a currency inside the blockchain
;
; A token is nothing more than a table "who has how much" plus the rule that only
; the holder can reduce their own entry. Loyalty points, shares and most of the
; "coins" one hears about work like this contract.
;
; Methods
;   mint(to, amount)       create tokens; the first caller becomes the owner of the
;                          contract, and from then on only the owner can mint
;   transfer(to, amount)   give away some of the caller's own tokens
;   balance_of(address)    tokens of an address
;   total_supply()         tokens in existence
;   owner()                who can mint, or 0 when nobody has minted yet
;
; Storage
;   "owner"                address of the owner
;   "total_supply"         always the sum of all the balances
;   "balance:<address>"    tokens of that address (missing means 0)
;
; Things to know
;   * The owner can mint without limit, which makes everybody else's tokens worth
;     less. Holders have to trust the owner; `total_supply` shows what happened.
;   * Deploying runs no code, so the contract cannot know who deployed it. Somebody
;     else could call `mint` first and become the owner. Nothing is lost then,
;     because the tokens are still worthless: check `owner` after your first mint,
;     and if it is not you, deploy again.
;   * A contract can store 1024 keys, hence about 1020 holders. When it is full,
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
    JUMPI read_field
    ARG 0
    PUSH "owner"
    EQ
    JUMPI read_field
    REVERT "unknown method"

; --- mint(to, amount) --------------------------------------------------------------

mint:
    PUSH "owner"
    SLOAD
    PUSH 0
    NE
    JUMPI check_owner       ; there is an owner already
    CALLER                  ; there is none: the caller takes the role
    PUSH "owner"
    SSTORE
check_owner:
    PUSH "owner"
    SLOAD
    CALLER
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

; `total_supply` and `owner` have the same name as the key they are stored under.
read_field:
    ARG 0
    SLOAD
    RETURN
