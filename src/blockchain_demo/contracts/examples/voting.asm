; VOTING - one address, one vote
;
; A ballot whose result anybody can check. The options are numbered from 1, and the
; question should say what each number stands for: "Lunch? 1 pizza, 2 sushi".
;
; Methods
;   init(question, options, deadline)   whoever deployed the contract opens the ballot,
;                                       with 2 to 10 options
;   vote(option)                        vote, before the block at height `deadline`
;   tally(option)                       votes for an option
;   leader()                            option with most votes; the lowest one in a tie,
;                                       0 when there are no votes
;   vote_of(address)                    what an address voted for, or 0
;   question() options() deadline()     read the ballot
;
; Storage
;   "question" "options" "deadline"     the ballot, which never changes
;   "votes:<option>"                    number of votes
;   "voted:<address>"                   the option chosen by that address
;
; Things to know
;   * ONE ADDRESS IS NOT ONE PERSON. Creating a thousand addresses costs nothing, so
;     only use this among people who trust each other. This is called a Sybil attack,
;     and it is also why blockchains do not choose their miners by a vote. Real
;     systems count coins or keep a list of allowed voters.
;   * Votes are public, and a vote cannot be changed.
;   * A contract can store 1024 keys, hence at least 1011 voters. Whoever controls
;     that many addresses can fill up the ballot.
;   * The contract refuses coins sent with a call. Deploy it with amount 0: coins
;     attached to the deployment are locked for ever.

.name "voting"

    VALUE
    NOT
    ASSERT "this contract does not accept coins"

    ARG 0
    PUSH "vote"
    EQ
    JUMPI vote
    ARG 0
    PUSH "init"
    EQ
    JUMPI init
    ARG 0
    PUSH "tally"
    EQ
    JUMPI tally
    ARG 0
    PUSH "leader"
    EQ
    JUMPI leader
    ARG 0
    PUSH "vote_of"
    EQ
    JUMPI vote_of
    ARG 0
    PUSH "question"
    EQ
    JUMPI read_field
    ARG 0
    PUSH "options"
    EQ
    JUMPI read_field
    ARG 0
    PUSH "deadline"
    EQ
    JUMPI read_field
    REVERT "unknown method"

; --- init(question, options, deadline) ---------------------------------------------

init:
    CALLER                  ; Deploying runs no code, so the ballot is set up by a call
    CREATOR                 ; that comes later. Without this check, anybody could be
    EQ                      ; faster than the author and ask another question.
    ASSERT "only the creator of the contract can open the ballot"
    PUSH "options"
    SLOAD
    NOT
    ASSERT "the ballot is already open"
    ARG 2
    PUSH 2
    GE
    ARG 2
    PUSH 10
    LE
    AND
    ASSERT "a ballot has 2 to 10 options"
    ARG 3
    HEIGHT
    GT
    ASSERT "the deadline must be a later block"

    ARG 1
    PUSH "question"
    SSTORE
    ARG 2
    PUSH "options"
    SSTORE
    ARG 3
    PUSH "deadline"
    SSTORE
    STOP

; --- vote(option) ------------------------------------------------------------------

vote:
    PUSH "options"
    SLOAD
    ASSERT "the ballot is not open yet"
    HEIGHT
    PUSH "deadline"
    SLOAD
    LT
    ASSERT "the ballot is closed"
    ARG 1
    PUSH 1
    GE
    ARG 1
    PUSH "options"
    SLOAD
    LE
    AND
    ASSERT "there is no such option"

    PUSH "voted:"
    CALLER
    CONCAT                  ; stack: key
    DUP 0
    SLOAD
    NOT
    ASSERT "you have already voted"
    ARG 1
    SWAP 1                  ; stack: option key
    SSTORE

    PUSH "votes:"
    ARG 1
    CONCAT                  ; stack: key
    DUP 0
    SLOAD
    PUSH 1
    ADD                     ; stack: key votes+1
    SWAP 1                  ; stack: votes+1 key
    SSTORE
    ARG 1
    LOG "voted"
    STOP

; --- leader() ----------------------------------------------------------------------

; A loop over the options. Loops are where contracts run out of gas: this one is
; safe only because `init` limits the number of options.
leader:
    PUSH 0                  ; best option so far
    PUSH 0                  ; its votes
    PUSH 1                  ; the option to look at
next_option:                ; stack: best most option
    DUP 0
    PUSH "options"
    SLOAD
    GT
    JUMPI finished          ; option > options: all of them have been seen
    PUSH "votes:"
    DUP 1
    CONCAT
    SLOAD                   ; stack: best most option votes
    DUP 0
    DUP 3
    GT                      ; stack: best most option votes votes>most
    JUMPI new_leader
    POP                     ; stack: best most option
    JUMP advance
new_leader:                 ; stack: best most option votes
    SWAP 2
    POP                     ; stack: best votes option
    DUP 0
    SWAP 3
    POP                     ; stack: option votes option
advance:
    PUSH 1
    ADD                     ; stack: best most option+1
    JUMP next_option
finished:
    POP
    POP                     ; stack: best
    RETURN

; --- Reading -----------------------------------------------------------------------

tally:
    PUSH "votes:"
    ARG 1
    CONCAT
    SLOAD
    RETURN

vote_of:
    PUSH "voted:"
    ARG 1
    CONCAT
    SLOAD
    RETURN

; These methods have the same name as the key they are stored under.
read_field:
    ARG 0
    SLOAD
    RETURN
