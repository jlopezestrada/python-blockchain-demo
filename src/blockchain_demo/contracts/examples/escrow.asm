; ESCROW - buying from a stranger
;
; Who goes first, the one who pays or the one who ships? With an escrow neither has
; to trust the other: the buyer pays the contract, the seller sees that the coins
; are there and ships, and the buyer then releases the coins. A third person, the
; arbiter, decides when the two disagree, but can never take the coins.
;
; Methods
;   deposit(seller, arbiter, deadline)  + coins    the caller becomes the buyer
;   release()    pay the seller; the buyer or the arbiter can do it
;   refund()     pay the buyer back; the seller or the arbiter can do it, and from
;                the block at height `deadline` on the buyer can too
;   status() buyer() seller() arbiter() deadline() amount()    read the deal
;
; Storage
;   "status"     "funded", then "released" or "refunded" (missing before `deposit`)
;   "buyer" "seller" "arbiter" "deadline" "amount"    the terms, which never change
;
; Why nobody can take coins that are not theirs
;   The only possible payouts are the whole amount to the seller or the whole amount
;   to the buyer. Before the deadline, buyer and seller can only decide in favour of
;   the other one. The first payout changes the status, so there is no second one.
;
; Things to know
;   * SELLERS MUST READ THE TERMS BEFORE SHIPPING: the buyer picked the arbiter and
;     the deadline. The contract only makes sure that the arbiter has an address of
;     their own. It cannot know that they are a friend of the buyer, or the buyer
;     under another address, who would always refund.
;   * After the deadline the buyer can take the coins back alone, so that they are
;     not lost when the seller and the arbiter disappear. A seller who has shipped
;     and does not get paid has to turn to the arbiter before the deadline.
;   * One contract is good for one deal, and whoever deposits first is the buyer. If
;     somebody is faster than you, your deposit reverts and only its fee is lost.
;     Deploy another one.
;   * Deploy it with amount 0: coins attached to the deployment are not part of the
;     deal and are locked for ever.

.name "escrow"

    ARG 0
    PUSH "deposit"
    EQ
    JUMPI deposit

    ; Every other method refuses coins, which would be locked otherwise.
    VALUE
    NOT
    ASSERT "this method does not accept coins"

    ARG 0
    PUSH "release"
    EQ
    JUMPI release
    ARG 0
    PUSH "refund"
    EQ
    JUMPI refund
    ARG 0
    PUSH "status"
    EQ
    JUMPI read_field
    ARG 0
    PUSH "buyer"
    EQ
    JUMPI read_field
    ARG 0
    PUSH "seller"
    EQ
    JUMPI read_field
    ARG 0
    PUSH "arbiter"
    EQ
    JUMPI read_field
    ARG 0
    PUSH "deadline"
    EQ
    JUMPI read_field
    ARG 0
    PUSH "amount"
    EQ
    JUMPI read_field
    REVERT "unknown method"

; --- deposit(seller, arbiter, deadline) + coins ------------------------------------

deposit:
    PUSH "status"
    SLOAD
    PUSH 0
    EQ
    ASSERT "there is a deal already"
    VALUE
    PUSH 0
    GT
    ASSERT "send the price with the call"
    ARG 3
    HEIGHT
    GT
    ASSERT "the deadline must be a later block"

    ; An arbiter who is also a party would decide in their own favour.
    ARG 2
    CALLER
    NE
    ARG 2
    ARG 1
    NE
    AND
    ASSERT "the arbiter must be neither the buyer nor the seller"

    ; With a mistyped address nobody could play that part. TRANSFER refuses invalid
    ; addresses and contracts; paying 0 coins checks the address and does no more.
    ARG 1
    PUSH 0
    TRANSFER
    ARG 2
    PUSH 0
    TRANSFER

    CALLER
    PUSH "buyer"
    SSTORE
    ARG 1
    PUSH "seller"
    SSTORE
    ARG 2
    PUSH "arbiter"
    SSTORE
    ARG 3
    PUSH "deadline"
    SSTORE
    VALUE
    PUSH "amount"
    SSTORE
    PUSH "funded"
    PUSH "status"
    SSTORE
    VALUE
    LOG "deposited"
    STOP

; --- release() ---------------------------------------------------------------------

release:
    PUSH "status"
    SLOAD
    PUSH "funded"
    EQ
    ASSERT "there is nothing to release"
    CALLER
    PUSH "buyer"
    SLOAD
    EQ
    CALLER
    PUSH "arbiter"
    SLOAD
    EQ
    OR
    ASSERT "only the buyer or the arbiter can release"

    PUSH "released"
    PUSH "status"
    SSTORE
    PUSH "amount"
    SLOAD
    LOG "released"
    PUSH "seller"
    SLOAD
    PUSH "amount"
    SLOAD
    TRANSFER
    STOP

; --- refund() ----------------------------------------------------------------------

refund:
    PUSH "status"
    SLOAD
    PUSH "funded"
    EQ
    ASSERT "there is nothing to refund"
    CALLER
    PUSH "seller"
    SLOAD
    EQ
    CALLER
    PUSH "arbiter"
    SLOAD
    EQ
    OR                      ; stack: seller-or-arbiter
    CALLER
    PUSH "buyer"
    SLOAD
    EQ
    HEIGHT
    PUSH "deadline"
    SLOAD
    GE
    AND                     ; stack: seller-or-arbiter buyer-after-the-deadline
    OR
    ASSERT "only the seller or the arbiter can refund, or the buyer after the deadline"

    PUSH "refunded"
    PUSH "status"
    SSTORE
    PUSH "amount"
    SLOAD
    LOG "refunded"
    PUSH "buyer"
    SLOAD
    PUSH "amount"
    SLOAD
    TRANSFER
    STOP

; --- Reading -----------------------------------------------------------------------

; These methods have the same name as the key they are stored under.
read_field:
    ARG 0
    SLOAD
    RETURN
