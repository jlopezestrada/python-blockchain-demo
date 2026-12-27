; NAME REGISTRY - names for addresses
;
; Nobody can remember an address. This contract sells names, first come first
; served, and a name then points to its owner. Domain names work like this, except
; that here no company can take a name away again.
;
; Methods
;   init(price)                     the operator, who deployed the contract, opens the
;                                   registry
;   register(name)  + coins         buy a free name; what exceeds the price is returned
;   lookup(name)                    address that owns the name, or 0 when it is free
;   transfer_name(name, new_owner)  give away a name of the caller
;   price() operator()              read the terms
;
; Storage
;   "price"         price of a name, which never changes (missing before `init`)
;   "name:<name>"   address of the owner of that name
;
; Things to know
;   * The price makes it expensive to grab thousands of names in order to resell
;     them. It goes straight to the operator, so the contract never keeps coins.
;   * Transactions are public before they are in a block. Somebody who sees your
;     `register` can try to be faster by paying a higher fee. You then get your coins
;     back, but not the name. (The usual cure is to publish a hash of the name first
;     and the name itself later.)
;   * "Alice", "alice" and "alice " are three different names, and some letters of
;     other alphabets look exactly like ours. Compare the address before you pay
;     somebody by name. The number 7 and the text "7" are the same name.
;   * A contract can store 1024 keys, hence 1023 names, of up to 251 characters.
;   * Deploy it with amount 0: coins attached to the deployment are locked for ever.

.name "name_registry"

    ARG 0
    PUSH "register"
    EQ
    JUMPI register

    ; Every other method refuses coins, which would be locked otherwise.
    VALUE
    NOT
    ASSERT "this method does not accept coins"

    ARG 0
    PUSH "lookup"
    EQ
    JUMPI lookup
    ARG 0
    PUSH "transfer_name"
    EQ
    JUMPI transfer_name
    ARG 0
    PUSH "init"
    EQ
    JUMPI init
    ARG 0
    PUSH "price"
    EQ
    JUMPI price
    ARG 0
    PUSH "operator"
    EQ
    JUMPI operator
    REVERT "unknown method"

; --- init(price) -------------------------------------------------------------------

init:
    CALLER                  ; Deploying runs no code, so the price is set by a call
    CREATOR                 ; that comes later. Without this check, anybody could be
    EQ                      ; faster than the operator and choose another price.
    ASSERT "only the operator can open the registry"
    PUSH "price"
    SLOAD
    NOT
    ASSERT "the registry is already open"
    ARG 1
    PUSH 0
    GT
    ASSERT "the price must be positive"
    ARG 1
    PUSH "price"
    SSTORE
    STOP

; --- register(name) + coins --------------------------------------------------------

register:
    PUSH "price"
    SLOAD
    ASSERT "the registry is not open yet"
    VALUE
    PUSH "price"
    SLOAD
    GE
    ASSERT "send at least the price of a name"
    ARG 1
    PUSH ""
    NE
    ASSERT "the name is empty"

    ; The prefix keeps the names, which strangers choose, apart from our own keys.
    ; Without it, looking up the name "price" would answer with a number.
    PUSH "name:"
    ARG 1
    CONCAT                  ; stack: key
    DUP 0
    SLOAD
    PUSH 0
    EQ
    ASSERT "the name is taken"
    CALLER
    SWAP 1                  ; stack: caller key
    SSTORE
    ARG 1
    LOG "registered"

    CREATOR                 ; the operator gets the price
    PUSH "price"
    SLOAD
    TRANSFER
    CALLER                  ; give the change back
    VALUE
    PUSH "price"
    SLOAD
    SUB                     ; stack: caller change  (TRANSFER ignores a payment of 0)
    TRANSFER
    STOP

; --- transfer_name(name, new_owner) ------------------------------------------------

transfer_name:
    PUSH "name:"
    ARG 1
    CONCAT
    SLOAD
    CALLER
    EQ                      ; a free name reads as 0, which is nobody's address
    ASSERT "only the owner of a name can transfer it"

    ; A mistyped address would lose the name for ever. TRANSFER refuses invalid
    ; addresses and contracts; paying 0 coins checks the address and does no more.
    ARG 2
    PUSH 0
    TRANSFER

    ARG 2
    PUSH "name:"
    ARG 1
    CONCAT
    SSTORE
    ARG 1
    LOG "transferred"
    STOP

; --- Reading -----------------------------------------------------------------------

lookup:
    PUSH "name:"
    ARG 1
    CONCAT
    SLOAD
    RETURN

price:
    PUSH "price"
    SLOAD
    RETURN

operator:
    CREATOR
    RETURN
