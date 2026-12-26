; NAME REGISTRY - names for addresses
;
; Nobody can remember an address. This contract sells names, first come first
; served, and a name then points to its owner. Domain names work like this, except
; that here no company can take a name away again.
;
; Methods
;   init(price)                     open the registry; the caller becomes the operator
;   register(name)  + coins         buy a free name; what exceeds the price is returned
;   lookup(name)                    address that owns the name, or 0 when it is free
;   transfer_name(name, new_owner)  give away a name of the caller
;   price() operator()              read the terms
;
; Storage
;   "operator"      who receives the price of every name
;   "price"         price of a name, which never changes
;   "name:<name>"   address of the owner of that name
;
; Things to know
;   * The price makes it expensive to grab thousands of names in order to resell
;     them. It goes straight to the operator, so the contract never keeps coins.
;   * Deploying runs no code, so the contract cannot know who deployed it. Somebody
;     else could call `init` first and collect the money. Nothing has been sold by
;     then: check `operator` after `init`, and if it is not you, deploy again.
;   * Transactions are public before they are in a block. Somebody who sees your
;     `register` can try to be faster by paying a higher fee. You then get your coins
;     back, but not the name. (The usual cure is to publish a hash of the name first
;     and the name itself later.)
;   * "Alice", "alice" and "alice " are three different names. The number 7 and the
;     text "7" are the same name.
;   * A contract can store 1024 keys, hence 1022 names, of up to 251 characters.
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
    JUMPI read_field
    ARG 0
    PUSH "operator"
    EQ
    JUMPI read_field
    REVERT "unknown method"

; --- init(price) -------------------------------------------------------------------

init:
    PUSH "operator"
    SLOAD
    PUSH 0
    EQ
    ASSERT "the registry is already open"
    ARG 1
    PUSH 0
    GT
    ASSERT "the price must be positive"
    CALLER
    PUSH "operator"
    SSTORE
    ARG 1
    PUSH "price"
    SSTORE
    STOP

; --- register(name) + coins --------------------------------------------------------

register:
    PUSH "operator"
    SLOAD
    PUSH 0
    NE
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

    PUSH "operator"
    SLOAD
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

; These methods have the same name as the key they are stored under.
read_field:
    ARG 0
    SLOAD
    RETURN
