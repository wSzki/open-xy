.include "sdk/platform/opxy-1.2.1/hook.inc"
.section .text
.align 2
.extern sdk_auto_portamento_prepare
.extern sdk_auto_portamento_release
.extern sdk_auto_portamento_returns
.extern sdk_auto_portamento_reset
.extern sdk_auto_portamento_setup
.extern sdk_auto_portamento_step

/* Use decodable indirect jumps in the module. Each stock successor either
 * writes P0 before reading it or leaves it dead. */
.macro STOCK_JUMP hi, lo
    P0.H = \hi;
    P0.L = \lo;
    JUMP (P0);
.endm

/* Both prepare entries take (voice, track, source, pitch, ...). Read the
 * incoming pitch from arg4, not the voice's old byte at +0x50. */
.macro AUTO_PREPARE symbol, resume
.global \symbol
.type \symbol, STT_FUNC
\symbol:
    HOOK_SAVE
    SP += -4;
    R0 = [SP + 16];
    R1 = [SP + 20];
    R2 = [SP + 24];
    R3 = [SP + 0xac];
    [SP + 12] = R3;
    CALL sdk_auto_portamento_prepare;
    SP += 4;
    HOOK_RESTORE
    LINK 0;
    [--SP] = (R7:4, P5:5);
    STOCK_JUMP 0x8d51, \resume
.size \symbol, .-\symbol
.endm
AUTO_PREPARE sdk_auto_portamento_new, 0xa826
AUTO_PREPARE sdk_auto_portamento_retrigger, 0xad0a

/* 8d51e268: bracket stock's erase/return with a synchronous event scope.
 * Stock itself may reenter note admission before returning to this wrapper. */
.global sdk_auto_portamento_release_hook
.type sdk_auto_portamento_release_hook, STT_FUNC
sdk_auto_portamento_release_hook:
    HOOK_SAVE
    SP += -8;
    R0 = [SP + 20];
    R1 = [SP + 24];
    R2 = [SP + 28];
    R3 = [SP + 0xb0];
    [SP + 12] = R3;
    R3 = [SP + 0xb4];
    [SP + 16] = R3;
    CALL sdk_auto_portamento_release;
    SP += 8;
    HOOK_RESTORE
    RTS;
.size sdk_auto_portamento_release_hook, .-sdk_auto_portamento_release_hook

.global sdk_auto_portamento_release_stock
.type sdk_auto_portamento_release_stock, STT_FUNC
sdk_auto_portamento_release_stock:
    LINK 0;
    [--SP] = (R7:4, P5:5);
    STOCK_JUMP 0x8d51, 0xe26e
.size sdk_auto_portamento_release_stock, .-sdk_auto_portamento_release_stock

/* 8d51e30c: after stock found the releasing voice and accepted mono/legato,
 * replay stock's drum exclusion. For a normal synth, only an AUTO release
 * scope can suppress the held-note scan. R7/R6/R5 are manager/track/source.
 * Both stock successors receive the original compare flags. P0 is dead
 * on the release edge; the drum edge has no saved frame to restore. */
.global sdk_auto_portamento_return_hook
.type sdk_auto_portamento_return_hook, STT_FUNC
sdk_auto_portamento_return_hook:
    CC = R1 == 0;
    IF !CC JUMP .Lrelease_stock;
    HOOK_SAVE
    R0 = R7;
    R1 = R6;
    R2 = R5;
    CALL sdk_auto_portamento_returns;
    CC = R0 == 0;
    IF CC JUMP .Lrelease_only;
    HOOK_RESTORE
    RTS;
.Lrelease_only:
    HOOK_RESTORE
.Lrelease_stock:
    STOCK_JUMP 0x8d51, 0xe35c
.size sdk_auto_portamento_return_hook, .-sdk_auto_portamento_return_hook

/* Both exact entry prologues take their track in R1. Never skip stock. */
.macro AUTO_RESET symbol, resume
.global \symbol
.type \symbol, STT_FUNC
\symbol:
    HOOK_SAVE
    R0 = [SP + 16];
    CALL sdk_auto_portamento_reset;
    HOOK_RESTORE
    LINK 0;
    [--SP] = (R7:5, P5:3);
    STOCK_JUMP 0x8d51, \resume
.size \symbol, .-\symbol
.endm
AUTO_RESET sdk_auto_portamento_repatch, 0xc80e
AUTO_RESET sdk_auto_portamento_stop, 0xcd92

/* 8d51acf4: (pitch state, track, source, target, amount, type). R5 is
 * 8d51aa70's forced-refresh flag; otherwise the saved RETS in that frame
 * identifies its immediate/deferred caller. Only the opted owner's stock
 * amount/type stack arguments can change; all six still reach 8d51a6d2. */
.global sdk_auto_portamento_setup_hook
.type sdk_auto_portamento_setup_hook, STT_FUNC
sdk_auto_portamento_setup_hook:
    HOOK_SAVE
    SP += -8;
    R0 = [SP + 20];
    R1 = [SP + 24];
    R2 = [SP + 28];
    R3 = [SP + 0xb0];
    [SP + 12] = R3;
    P0 = [FP];
    R3 = [P0 + 4];
    CC = R5 == 0;
    P1 = 0;
    IF !CC R3 = P1;
    [SP + 16] = R3;
    CALL sdk_auto_portamento_setup;
    CC = R0 == 0;
    IF CC JUMP .Lsetup_stock;
    R3 = 1;
    [SP + 0xb8] = R3;
    BITCLR (R0, 0);
    [SP + 0xb4] = R0;
.Lsetup_stock:
    SP += 8;
    HOOK_RESTORE
    STOCK_JUMP 0x8d51, 0xa6d2
.size sdk_auto_portamento_setup_hook, .-sdk_auto_portamento_setup_hook

/* 11a09398: 12 bytes for a far CALL, starting at the exact stock CALL.
 * R0/R1 are pitch state/track words. Update only +8 before the real
 * smoother, which owns clamp and publishes history. Then replay the full
 * following stock packet (R0 = ROT R5 BY 0 || P1 = [FP + 8] || NOP)
 * in the original renderer frame. The continuation at 11a093a4 and its
 * stock wheel/fine-tune calls are outside the splice. */
.global sdk_auto_portamento_step_hook
.type sdk_auto_portamento_step_hook, STT_FUNC
sdk_auto_portamento_step_hook:
    HOOK_SAVE
    R0 = [SP + 12];
    R1 = [SP + 16];
    CALL sdk_auto_portamento_step;
    HOOK_RESTORE
    [--SP] = RETS;
    P0.H = 0x11a0;
    P0.L = 0x9250;
    CALL (P0); /* 11a09250 starts with P0 = R0. */
    RETS = [SP++];
    R0 = ROT R5 BY 0 || P1 = [FP + 8] || NOP;
    RTS;
.size sdk_auto_portamento_step_hook, .-sdk_auto_portamento_step_hook
