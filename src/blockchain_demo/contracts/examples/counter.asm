; COUNTER - the "hello world" of smart contracts
;
; A number that anybody can increase and nobody can decrease or reset. Not even
; the author can: the code is on the chain and this is all it does.
;
; Methods
;   increment()   add one and return the new count
;   get()         return the count
;
; Storage
;   "count"       how often `increment` was called (missing means 0)
;
; Money
;   The contract has no way to pay out, so it refuses coins sent with a call.
;   Deploy it with amount 0: coins attached to the deployment are locked for ever,
;   because no code runs then that could refuse them.
;
; In the comments below, "stack:" lists the stack with the top on the right.

.name "counter"

    ; No method accepts coins. NOT turns 0 into 1, and ASSERT reverts on 0. A
    ; revert gives the coins back to the caller.
    VALUE
    NOT
    ASSERT "this contract does not accept coins"

    ; Dispatch. A program always starts at its first instruction, so by convention
    ; argument 0 names the method, and we jump to the code of that method.
    ARG 0
    PUSH "increment"
    EQ
    JUMPI increment
    ARG 0
    PUSH "get"
    EQ
    JUMPI get
    REVERT "unknown method"

increment:
    PUSH "count"
    SLOAD               ; stack: count          (0 the first time)
    PUSH 1
    ADD                 ; stack: count+1        (would revert, not wrap, at the maximum)
    DUP 0
    PUSH "count"
    SSTORE              ; stack: count+1        (SSTORE takes the key and the value)
    DUP 0
    LOG "incremented"   ; stack: count+1        (events let applications follow along)
    RETURN

get:
    PUSH "count"
    SLOAD
    RETURN
