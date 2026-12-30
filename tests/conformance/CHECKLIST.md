# Coverage checklist

Each line becomes a sentence, a ladder, and a row in the report. `[x]` lines name the cases that cover them (`group/id`); `[ ]` lines are still open, most of them waiting on a harness that does not exist yet (mode switching for STOP->RUN, a subroutine home called from main, send/receive).

## Scan
- [ ] patch values consumed after one scan
- [ ] patch applied before logic, on the same scan
- [ ] forces persist across scans
- [x] fault flags (SC40/SC43/SC44): which later instruction clears them (SC40 clears at the next Math, SC43/SC44 at the next Copy-family instruction or Math. Cases: `system/division_flag_clears_each_scan`, `system/out_of_range_flag_clears_each_scan`, `system/address_flag_clears_each_scan`)
- [x] fault flags after a coil, an open rung, a timer, a counter (SC43/SC44), and after a hex-mode Math (SC40) (none of the four clears SC44, `system/address_flag_vs_other_instructions`. `system/out_of_range_int_vs_other_instructions` asks the same of SC43 with an Int overflow, and `system/division_flag_vs_hex_math` asks it of SC40 after a hex-mode Math.)
- [x] fault flags over a scan boundary and on a false rung. SC40 and SC46 carry into the next scan (`flag_carry/math_flags_carry`). A Math on a false rung and a oneshot Math that does not fire clear SC40, SC43 and SC44 (`flag_steps/*`, `flag_reads/unpowered_division`, `flag_reads/oneshot_held`). A false Copy, a oneshot Copy that does not fire and the boxes leave them. A Math that runs clears SC46 (`flag_reads/math_after_sqrt`).
- [x] which stores raise SC43 (part `system`): a Math that wraps (`faults/math_store_out_of_range`); a Copy that clamps (`faults/copy_clamp_out_of_range`); RAND with equal bounds is a Math error (`faults/rand_wide_bounds_flags`) and with equal Real bounds writes 0 with no flag (part `control`, `paste_risk/rand_real_bounds`); RAND with bounds that differ draws over its whole constant bounds (an Int keeps a draw's low 16 bits with SC43), and from DFs, which CLICK's editor refuses typed in, writes 0 (`faults/rand_unequal_bounds`)
- [x] a Copy through a pointer below its bank: SC44, destination untouched; past it: no flag, and no wrap or clamp into the bank (part `system`; `faults/pointer_past_bank`, `faults/pointer_past_bank_lands`)
- [x] Inf and NaN in a Real (part `system`): ^ overflow (`faults/power_overflow_is_inf`), float32 intermediates (`faults/real_intermediate_range`), Inf/NaN arithmetic and NaN compares (`faults/inf_and_nan_arithmetic`), Math of Inf/NaN into an Int or a Dint (`faults/non_finite_math_into_int`), Copy of Inf/NaN into an Int (`faults/copy_non_finite_to_int`) and into text (`faults/copy_inf_to_text`), SIN(Inf) and SQRT(-Inf) (`faults/non_finite_functions`)
- [x] a Math step past the largest double or below the smallest normal one, inside a formula (`math_range/double_overflow`, probe)
- [x] a minus sign before a DF that holds Inf, NaN or 0, and before a DS that holds 0 (`math_range/minus_sign`, probe)
- [x] the sign of the 0 that a division or MOD by zero gives, with each sign of dividend (`math_range/by_zero`, probe)
- [x] the sign of the 0 of a sum, of a MOD of 0, and of -0.0 times or divided by a negative value (`math_range/zero_sum`, probe)
- [ ] the sign of the 0 of a zero times 0.5, 3.0 or 1.0E+30, with each sign. Reading rounds b20 and b22 read these, and no case does. They need a part of their own, because follow5_reads is full
- [ ] the order of a minus sign before a bracket with `/` and with MOD: `- ( DF 5.0 ) / DF 0.0` and `- ( DF 5.0 ) MOD DF 0.0` into a DF. Reading round b20 read +0.0 for each, so the minus sign applies first (`READINGS` in `tests/click/test_click_formula.py`). No case reads them
- [ ] a Modbus Send/Receive Slave ID out of range (SC43): needs a second Modbus device; a DF holding Inf or NaN read over Modbus or on the display: the harness reads slot DS only
- [x] first scan after STOP->RUN: SD9 = 0 with SC3 on (`system/first_scan_counter_and_clock`); SD9's wrap (`system/scan_counter_wraps_to_zero`)
- [x] edge and counter memory at STOP->RUN (`coils/edge_on_first_scan`, `counters/first_scan_input_already_on`)
- [x] first_scan true once, on scan 0 (`boot_read/first_scan_edges`, probe)
- [ ] first_scan re-triggers on STOP->RUN: read by a person (`boot_read/first_scan_edges`, see "First load" in `RUNNING.md`)
- [x] scan clock on when SD9 is even (`system/scan_clock_follows_counter`)
- [ ] fixed scan mode (SC202, SD13) gives a scan count as a number: read in part `fixed_scan`, for curiosity (each case holds the setting it was counted under; "Fixed scan part" in `RUNNING.md`)
- [x] scan_counter steps by one every scan (`system/scan_counter_steps_by_one`)
- [ ] scan_counter resets on STOP->RUN: read by a person (`boot_read/first_scan_edges`)
- [x] clock toggles fire at their nominal rate (`system/clock_bits_toggle_at_their_rate`)
- [x] mode_run readable from ladder (`system/mode_bits_on_in_run`), still on after a math error (read by the harness: `math_error/math_errors_do_not_stop`)
- [x] RTC advances while the ladder runs (`system/rtc_seconds_advance`)
- [x] RTC set from the ladder (SC53/SC55) applies; a bad date or time raises SC54/SC56 (`rtc_set/date_and_time_apply`, probe)
- [ ] STOP->RUN clears scan_id and scan_counter: read by a person (`boot_read/first_scan_edges`); what a boot keeps (`boot_read/what_survives`)

## Rung semantics
- [x] rows solve live, top to bottom: a branch reads its contacts when the solve reaches it (`rungs/branch_sees_rung_entry`)
- [x] CLICK refuses a box below another output on one wire (C000A: all inputs (pins) of a box must start from the same branch), so a box's legs never read a row above it in the same wire (`rungs/box_leg_reads_rows_above` and the `solve_order` box-leg cases retired)
- [x] source order within a rung (`rungs/memory_is_immediate`)
- [x] branches AND with parent (`rungs/branch_and_with_parent`)
- [x] nested branches read live too (`rungs/nested_branches_see_rung_entry`)
- [x] last rung wins on shared coil (`rungs/last_rung_wins_shared_coil`)
- [x] a continued rung is one more row, read live (`rungs/continued_shares_snapshot`, `rungs/continued_chain_breaks`)
- [x] solve order: every topology where an earlier part of a rung writes what a later part reads, each annotated order-dependent or not (`ORDER_DEPENDENT` in `test_solve_order.py`, which also maps the four `rungs` live-read cases and folds in the `SOLVE_ORDER` maps of `test_row_solve.py` and `test_cont_box.py`)
- [x] rows in series read the rows above (`solve_order/row_series_reads_rows_above`); a row does not see a row below, and the rung is solved once (`solve_order/row_reads_row_below`)
- [x] sibling branches inside a branch, and a later branch reading an inner branch's write (`solve_order/sibling_branch_reads_sibling_above`, `solve_order/outer_row_reads_inner_branch_write`)
- [x] an OR on the rail is solved once, before the outputs (`solve_order/input_or_legs_read_before_outputs`); an OR on a branch reads live (`solve_order/branch_or_reads_row_above`)
- [x] output bus: an operand sees the coil above it (`solve_order/bus_operand_sees_coil`); the last coil write wins (`solve_order/bus_coils_last_write_wins`)
- [x] a wire does not see a later continued wire's write (`solve_order/continued_reads_later_wire`)
- [x] a box leg does not see a continued wire below the box (`solve_order/box_leg_reads_row_below`)
- [x] For body: a body rung sees the body rung above it in the same pass (`solve_order/for_body_rung_reads_body_rung_above`)
- [x] an edge contact on a branch reads the rows above it (probe; `row_solve/edge_on_branch_reads_row_above`)
- [x] an edge contact under an unpowered branch still tracks its bit (probe; `row_solve/edge_under_unpowered_branch`)
- [x] a continued wire below a box re-reads the trunk after the box writes (probe; `row_solve/continued_after_box_rereads_trunk`)
- [x] a box on a continued wire: its pins and its enable read the wire above (probe, part `control`; `cont_box/box_pin_on_continued_wire`, `cont_box/box_enable_on_continued_wire`)
- [x] an edge contact after a false contact, on a box's enable and pin path (`row_solve/edge_on_box_path_after_false_contact`) and on a branch's own prefix (`row_solve/edge_after_false_contact_in_branch`)
- [x] the box on a continued wire against the box on its own rung (`cont_box/box_pin_on_own_rung`)
- [x] a box rung with no contact in front of its own, drawn from the rail as CLICK redraws pins teed off a bare wire (`cont_box/box_tee_without_trunk`)
- [x] a For body split at a box into separate body rungs (`paste_risk/loop_body_split`)
- [x] the drum's correction scan with an enable and a jog of its own (`row_solve/correction_scan_with_free_enable`)
- [ ] a plain reset of a counter or timer bit (`reset(CT1)`, `reset(T1)`) and the accumulator: the exporter refuses the write (`bank-not-allowed`), so no case yet
- [ ] whether a NOP or a blank row splits a rung's solve: no drawing tells L from a split (`test_row_solve.py` docstring)
- [ ] solve order around a `call()` between the rows of one rung (the home exists, `in_main=True`, but no such case yet); a branch row in a For body rung (pyrung refuses `branch()` inside `forloop()`)
- [ ] empty rung (NOP): nothing to observe. CLICK keeps a contact before NOP and reports it in its Syntax Check (C0003), which `CLK_NOP_NO_COIL` flags. A NOP fed by a bare wire is dropped, so `rungs/nop_rung_takes_snapshot` is retired. The exporter draws an empty rung as a CLICK rung of its own, and a bare NOP round-trips (`tests/click/test_codegen.py`)
- [x] subroutines: same rules (every case runs inside its group's subroutine)
- [x] a subroutine called twice a scan: an edge contact fires once per edge (`call_twice/rise_once_per_scan`, pending S3)
- [x] call into a subroutine from a For body (probe; `loop_call/call_inside_loop`; a call from a group's own subroutine is nested, which CLICK refuses and `CLK_NESTED_CALL` flags)
- [x] a conditional END in main keeps the state of a TOF, a timer in seconds and a down counter below it (part `end_early`, `end_early/tof_held`, `end_early/seconds_held`, `end_early/down_counter`). A CLICK was read keeping the state of an Out, a TON, a TONR and an up counter, and a CLICK run on 2026-11-28 kept all three.
- [ ] subroutine memory writes visible to the caller after the call
- [x] forloop runs N times in one scan (`loop/loop_runs_n_times`)
- [x] forloop body sees its own prior-iteration writes (`loop/loop_runs_n_times`)
- [ ] forloop loop.idx indirect addressing
- [x] forloop over a Real count: CLICK's editor refuses one, and a pasted one stops the PLC on its watchdog (in-process only; `for_count/non_finite_count`)
- [x] forloop dynamic count == 0: no iteration (`loop/zero_count`); -1 runs 65535 (unsigned 16-bit) (`loop/negative_count_reads_unsigned`, in-process only); a DD count is read whole, 65536 runs 65536 (`for_wide/count_forms`), and signed, -1 runs none (`for_dd_minus/minus_one_count`). A DD of -65535 or -2 and a CTD of -1 run none too. A constant is read whole, so 70000 runs 70000 (`for_signed/minus_counts`)
- [x] forloop (`loop` group, F1-F14, F17-F19): a false For rung skips its body (F2); count read as unsigned 16-bit (F3); count read once (F4); body-rung contacts per iteration (F5); edges inside a loop (F6, pending S3); timers accumulate per iteration (F7); counters count edges across iterations (F8); Break leaves the innermost loop (F9) after the earlier body rungs (F10); Continue skips the rest of one iteration (F11, F12); a Break contact sees same-iteration writes (F13); a one-shot re-arms on an iteration its rung is false (F14); a body one-shot holds while its For rung is false (F17); an edge contact's memory across iterations of one scan (F18, pending S3); a timer and a counter in a skipped body hold, reset unscanned (F19)
- [ ] forloop inner one-shot: does CLICK reject it (C0111) or ignore it (F15); a loop in a called subroutine counts toward depth 3 (F16, probe at depth exactly 3, `loop_call/loop_in_called_subroutine`; depth 4 is refused by the exporter, so CLICK's own C010D is not probed); body-rung contacts per iteration around a call (`loop_call/body_contact_after_call`)

## Memory
- [x] rung N+1 sees rung N's writes, same scan (`rungs/global_mutation`)
- [x] Bool default False (`rungs/branch_and_with_parent`)
- [ ] Int default 0
- [ ] per-slot default override
- [ ] default_factory by address
- [ ] Bool non-retentive by default
- [ ] Int / Dint / Real retentive by default
- [ ] retentive survives STOP->RUN
- [ ] non-retentive resets on STOP->RUN
- [ ] both reset on cold (no battery) reboot

## Numerical handling
- [x] Int wrap at 32767 (`numeric/int_calc_wraps`)
- [x] Dint wrap at 2^31 (`numeric/dint_calc_wraps`)
- [x] Word wrap at 65535 (`numeric/word_calc_wraps`)
- [x] Real precision: pyrung keeps 64 bits, CLICK 32 (`numeric/real_is_64_bit_in_pyrung`, expected to fail on a CLICK: a documented deviation)
- [x] Real range: an overflow stores +/-Inf with SC43 (`numeric/real_overflow_stays_finite`)
- [x] a Dint quotient into an Int: a Math constant into an Int is used whole (`numeric/dint_quotient_into_int`)
- [x] an Int Math constant in 32768..65535 or below -32768, a float constant, and RAND bounds past 16 bits (probes; `numeric/int_math_wide_constant`, `numeric/int_math_rand_wide_bounds` (0), `numeric/int_math_real_operand_constant`)
- [x] division by zero -> 0 + fault (`numeric/div_by_zero`)
- [x] a REAL division by zero (1/0, -1/0, 0/0) -> 0 + SC40, not +/-Inf or NaN (`numeric/real_div_by_zero`)
- [x] math domain error (sqrt, ln/log, asin/acos) -> 0 + SC46 until the next Math, and the PLC stays in RUN (`math_error/math_errors_do_not_stop`)
- [x] a MOD by 0, 0 ^ 0 and ABS(-32768) zero their own term, and 0 ^ -1 is +Inf, Int and Real (`term_zero/quiet_terms`, `term_zero/abs_int_min`, `term_zero/real_quiet_terms`)
- [x] copy clamps, Math wraps (`numeric/copy_clamps_calc_wraps`)
- [x] copy argument order is source -> dest (`numeric/copy_source_to_dest`)
- [x] Math mode inference (hex vs decimal) (`numeric/word_math_unsigned`)
- [x] Math WORD-only infers hex mode (`numeric/word_math_unsigned`, `numeric/hex_literal_is_decimal`)
- [ ] Math mixing WORD and non-WORD: validator finding math-operand-bank (a static finding, not a ladder case)
- [x] Math intermediates are wider than 32 bits, on a CLICK too (`numeric/intermediate_exceeds_32_bits`, `numeric/intermediate_fits_32_bits`)
- [x] a MOD by 0 sets SC46, in decimal and hex mode (`math_flags/mod_by_zero`)
- [x] a negative hex result sets SC43 after a minus, +, *, / or MOD, and not after AND, OR or XOR (`math_flags/minus_sets_sc43`, `last_op_sets_sc43`, `bitwise_unsigned`). The step after an OR reads its 16 unsigned bits (`math_flags/or_result_unsigned`)
- [x] a hex division or MOD by 0 inside a formula gives 0 and the formula goes on (`math_flags/hex_by_zero_goes_on`)
- [x] a Math on a false rung clears SC46 and writes nothing, and a coil rung leaves it (`math_flags/false_rung_clears_sc46`)
- [x] a hex Math rounds each division down (`hex_divmod/division_truncates`), also when the dividend is below 0 (`hex_div_down/negative_quotient`). A hex MOD truncates, and a negative result sets SC43 (`hex_divmod/mod_truncates`). It reads each DH unsigned and does not cut a product to 16 bits before a MOD (`hex_divmod/product_not_cut`)
- [x] in a hex Math, a minus sign before a typed constant applies first, so `- 5h MOD DH` with DH = 3h is FFFEh, and FFFBh is the constant 65531 (`hex_div_down/minus_constant`, read on a CLICK in b29, run on a CLICK on 2026-11-28)
- [x] a decimal Math computes a power as a double. A DS or a DD keeps the double's low bits (`pow_doubles/low_bits_into_dd`, `pow_doubles/double_low_bits`), and a power past the double range stores 0, or +Inf in a DF (`pow_doubles/infinite_power`). Each such store sets SC43

## Per instruction
### Conditions
- [ ] TXT = and not-equal against a literal and a TXT (`text_compare/txt_against_literal_and_txt`), with a blank, never written or cleared, on one side and on both (`text_compare/never_written`, `text_compare/cleared`), against a space (`text_compare/blank_and_space`) and the blank literal `$00` (`text_compare/blank_literal`); part `text_flasher`, unread on hardware

### Coils
- [x] out follows rung (`coils/out_follows_rung`)
- [x] out oneshot fires for one scan only (`coils/out_oneshot_fires_one_scan`)
- [x] out oneshot re-fires after rung goes False then True again (`coils/out_oneshot_refires`)
- [x] rise / fall fire one scan (`coils/rise_fall_fire_one_scan`)
- [x] each edge contact keeps its own memory, not the bit's end-of-scan value (`coils/edge_sees_previous_scan_end`, `coils/edge_before_its_writer`; in a loop and across calls: `loop/edge_contact_inside_loop`, `loop/edge_memory_across_iterations`, `call_twice/rise_once_per_scan`)
- [x] edge memory behind an open contact and in a false rung's branch: scanned, not powered (`coils/edge_behind_open_contact`, `coils/edge_in_false_rung_branch`)
- [x] latch / reset stickiness (`coils/latch_reset_sticky`)
- [x] toggle flips once per OFF->ON and holds (O1) (`out/toggle_flips_once_per_edge`)
- [x] debounce TD keeps counting past its preset while steady (O2); a bounce restarts the timing side (O3) (`out/debounce_td_keeps_counting`, `out/debounce_bounce_restarts_on_side`)
- [x] flasher with its rung false: TDs kept and frozen, and the restart is a fresh on phase (O4; `out/flasher_restarts_with_on_phase`)
- [x] flasher restarted with its off TD frozen mid-phase, its on preset then lowered below the on TD: the off phase runs on from the frozen TD or from 0 (`flasher_td/frozen_off_td_at_lowered_preset`, part `text_flasher`; read on hardware 2026-11-05: from 0, the restart clears it)
- [x] timed (not maintained) needs a fresh edge after timing out (O5) (`out/timed_needs_fresh_edge`)
- [x] Out coil variants never set the phase timer's T bit (O6) (`out/out_coil_sets_timer_done`)

### Timers and counters
- [x] TON auto-reset, drops Acc and Done together when rung goes false (`timers/ton_auto_reset`)
- [x] TON enable: the enabling scan's dt counts and Done is judged on that scan, so a 0 ms preset is done on the scan its rung goes true (hardware-verified per `tests/core/test_timers.py`; `timers/ton_done_on_enabling_scan`)
- [x] RTON holds Acc and Done across rung-false (`timers/rton_holds_across_rung_false`)
- [x] RTON reset sets Acc=0, Done=False, frac=0 and does not judge Done again on the reset scan (`timers/rton_reset_gap`)
- [x] TOF never-enabled: Done stays False and Acc 0 while the rung has never been True, unlike a TOF whose rung fell (`timers/tof_never_enabled`)
- [x] TOF: Done True and Acc 0 while rung True; Acc counts only when rung false (`timers/tof_times_only_when_false`)
- [x] TOF enable sets Done=True, Acc=0, frac=0 in a single atomic write -- no transition scan where Done is stale (`timers/tof_enable_atomic`)
- [x] TOF Done flips False when Acc reaches preset (`timers/tof_times_only_when_false`)
- [x] timer Acc clamp at 32767 (`timers/acc_clamps_at_32767`, TD seeded at 32000)
- [x] timer Acc continues past preset up to 32767 clamp (`timers/acc_clamps_at_32767`, `timers/tof_times_only_when_false`)
- [x] timer fractional ms accumulation across scans (`timers/fractional_accumulation`)
- [ ] timers in different units with one delay are Done on one scan: do all units come off one clock (part `units`, `unit_pairs/one_second`, `unit_pairs/three_seconds`, `unit_minute/one_minute`, `unit_minute/thirty_seconds`)
- [ ] the scan a timer, an off-delay and a time drum's step end on as a CLICK counts them at a 100 ms scan, for curiosity (part `fixed_scan`, `fixed_scan/seconds_and_ms`, `fixed_scan/off_delay_and_drum`)
- [x] timer resumes if preset raised mid-count (`timers/preset_raised_resumes`)
- [x] timer fires immediately if preset lowered below Acc (`timers/preset_lowered_fires_at_once`)
- [x] timer preset resolved dynamically each tick (the two preset cases above)
- [x] counter counts rising edges of its inputs, not scans; a held input is not counted again after a reset (`counters/level_vs_edge`, `counters/held_input_not_recounted`, pending S2)
- [x] counter edge on a reset scan; up and down edges on one scan (`counters/edge_on_reset_scan`, `counters/up_down_same_scan`)
- [x] counter resumes if preset raised mid-count (`counters/preset_raised_resumes`)
- [x] counter survives rung going false (no auto-reset) (`counters/survives_rung_false`)
- [x] counter Acc clamp at Dint range (`counters/acc_clamps_at_dint_range`)
- [x] counter reset sets Done=False, Acc=0 and returns; Done is recomputed against the preset on the very next scan, counting or not, as CLICK's help says of a down counter ("CT1 is turned on immediately after [Reset] is turned off", `clickplc_reference/counters.md`) (`counters/reset_zero_preset`)
- [x] counter preset lowered while idle: Done turns on without a count (undocumented by CLICK; `counters/preset_lowered_while_idle` is the probe)
- [x] counter reset with preset<=0: Done stays False for one scan even though Acc>=preset (`counters/reset_zero_preset`)
- [x] counter preset resolved dynamically each scan (`counters/preset_raised_resumes`, `counters/preset_lowered_while_idle`)
- [x] count_down starts at 0, counts negative, done at Acc <= preset (`counters/count_down_negative`, `counters/count_down_done_at_preset`)

### Copy
- [x] copy converters: to_value, to_ascii, to_text, to_binary (`text/value_vs_ascii`, `text/to_text_suppress`, `text/to_binary`)
- [x] to_value vs to_ascii on the same CHAR ('5' -> 5 vs 53) (`text/value_vs_ascii`)
- [x] to_ascii of default/null TXT ($00) writes 0 to destination (not a no-op) (`text/null_ascii`); to_value of NUL writes 0 (`text/to_value_rejects`, pending TEXT)
- [x] to_text suppress_zero default vs fixed-width (`text/to_text_suppress`, `text/to_text_fixed`, `text/to_text_fixed_negative`)
- [x] to_text with termination_code appends one char after the digits (`text/to_text_termination`)
- [x] to_text of a hex constant writes hex digits, 4 of them with Do not suppress zero (`txt_bytes/hex_constant`)
- [x] copy literal string fans out across consecutive txt slots (`text/literal_fanout`)
- [x] a text Copy of a Windows-1252 character stores its Windows-1252 byte, 80h for the euro sign and 92h for a right single quote (`txt_bytes/euro_and_quote`, read on a CLICK in b29, run on a CLICK on 2026-11-28)
- [x] a Copy of `$0A`, `$1F`, `$7F` or `$81` writes that one byte and no closing 00h, and `"A$0AB"` writes five plain characters (`txt_bytes/hex_codes`, `txt_bytes/quoted_code`, read on a CLICK in b31, run on a CLICK on 2026-11-28)
- [ ] blockcopy only supports to_value / to_ascii converters
- [x] blockcopy length match (`block/blockcopy_range`)
- [x] fill writes constant (`block/fill_constant`)
- [x] pack_bits / unpack_to_bits (`block/pack_bits_int`, `block/unpack_bits`)
- [x] pack_bits into REAL stores the raw IEEE-754 bit pattern (`block/pack_bits_real`)
- [x] pack_words / unpack_to_words (`block/pack_words`, `block/unpack_words`)
- [x] pack_words first source is the low word (`block/pack_words`)
- [x] pack_text into WORD parses hex; into INT/DINT parses signed decimal (`text/pack_text_word_hex`, `text/pack_text_int`, `text/pack_text_dint`)
- [x] pack_text on numeric with leading whitespace faults unless allow_whitespace (`text/pack_text_whitespace`)
- [x] pack_text into INT/DINT clamps with the out-of-range fault, stops at a point and refuses any other non-digit with the fault (`text/pack_text_int`, `text/pack_text_dint`, `text/pack_text_int_fraction`); TXT is 8-bit (`text/to_binary`)
- [x] copy/fill executes every scan while rung true (not edge-triggered) (`block/every_scan`)
- [x] a Copy of 5 into a pointer past the DD bank lands, with no flag (pending PASTBANK; `past_write/past_bank_write`; WRITES PAST THE BANK, one address, DD1531, read before the write and written only if it reads 0, then cleared)

### Math
- [ ] store probes (part `math`, expectation = pyrung's reading; `store_probe`): RAND bounds past 16 bits into an Int, and into a Dint, Word and Real (`store_probe/rand_int_cuts`, `store_probe/rand_other_stores`); RAND of equal integer tags, a DF bound in a larger Math, equal constants in one (`store_probe/rand_tag_bounds`); a float literal, a division and ABS as RAND bounds (`store_probe/rand_bound_forms`, retired: the editor takes only an integer constant or a DS/DD address); -Inf and NaN copied as text (`store_probe/inf_and_nan_to_text`); a Math of NaN into a Dint and a Copy of +/-Inf into a Word (`store_probe/non_finite_into_word`); a finite Real copied into a TXT and a Copy that clamps (`store_probe/real_into_text_and_fill`). Not expressible, so not probed: a Copy of an expression (CLK_EXPR_ONLY_IN_MATH), a Math of NaN or an infinity into a Word (math-operand-bank), and Modbus receive stores

### Drum, shift, search
- [x] shift register direction by range order (`shift/forward_range_shifts_up`; `shift/reversed_range_shifts_down` in-process only)
- [x] shift register: reset takes precedence over clock if both true same scan (`shift/reset_beats_clock`, `shift/reset_swallows_the_edge`)
- [x] shift register: rung power is the shift-in value (`shift/data_is_the_rung_at_the_edge`)
- [x] drum events are edge-based (`drum/events_are_edges`)
- [x] time & event drum events are levels: one already on ends the step when its time is up (D3) (`drum/te_level_event_already_on`)
- [x] time & event step keeps timing past its duration while it waits for the event (D1) (`drum/te_acc_counts_while_waiting`)
- [x] drum reset wins, jump beats jog; a paused drum takes jog, jump and reset and leaves its outputs (`drum/reset_jump_jog_order`, `drum/paused_drum_jogs_and_resets`, `drum/paused_drum_jumps`)
- [x] drum reset is a level that turns every output off (`drum/reset_no_stale_outputs`); a jog rising on a reset scan is spent (`drum/reset_swallows_held_jog`)
- [x] drum completion turns its outputs off; a jog brings them back, a jump does not (`drum/completion_turns_outputs_off`)
- [x] drum jump/jog do NOT clear completion flag -- only reset does (`drum/jump_jog_keep_completion`)
- [x] drum jump/jog are edge-triggered (no double-fire on sustained condition) (`drum/jump_jog_edge_triggered`)
- [x] drum time accumulator resets on step transition (jump, jog, advance, reset) (`drum/time_acc_clears_on_every_transition`)
- [x] a step entered with its event already on: an event drum waits for a new edge, a time & event drum takes the level (`drum/events_are_edges`, `drum/te_level_event_already_on`)
- [x] drum step auto-corrects to 1 if current_step tag holds an invalid value (`drum/invalid_step_corrects_to_1`)
- [x] a jog on an invalid step: that scan leaves the step and the outputs alone, the next corrects to step 1 and writes no output (`drum/pins_read_before_step_fix`, its tee twin); the correction alone, a jump to the drum's own step register, a jog on the last step (probes; `drum/correction_without_jog`, `paste_risk/jump_to_own_step_register` (part `control`), `drum/jog_on_last_step`)
- [x] a drum's state scan by scan after a bad step, with and without a jog, and a further jog on a drum completed on its last step (`drum_trace/tied_jog`, `drum_trace/free_jog`, `drum_trace/free_no_jog`, `drum_trace/jog_again_after_last_step`)
- [x] whether a running drum writes its outputs each scan, and a step written to its register while running or paused (`drum_trace/output_reset_while_running`, `drum_trace/step_written_while_running`, `drum_trace/step_written_while_paused`)
- [ ] drum probes on `time_drum` and `time_event_drum`, side by side, scan by scan (parts `drum1` and `drum2`, expectation = pyrung's reading until a CLICK answers, or CLICK's where one has; `drum_rule`, `drum_jump`, `drum_settle`, `drum_close`, `drum_idle`):
  - the drum rule on each kind: outputs written on a move or the rung coming back, not every scan (`drum_rule/writes_on_move_only`), a step written while running or paused (`drum_rule/writes_on_move_only`, `drum_rule/writes_on_return`)
  - the correction: a bad step with a jog, a bad step with no jog, a jog on the default step 0 on a first scan (`drum_rule/writes_on_return`, `drum_rule/bad_step_and_first_scan_jog`), and a correction scan that also moves (a time drum past step 1's preset, a time & event drum's event step) (`drum_rule/correction_moves`)
  - a jog on the last step, and a further one (`drum_rule/last_step_jog`); a paused jog on the last step and on a bad step (`drum_jump/paused_jog_cases`)
  - a jump with a jog on the last step, a jump to the step the drum is on (`drum_jump/jump_with_jog_and_to_own_step`); a jump after completion, a jog forward with a jump, and a time or event step ending a completion after a jump (`drum_jump/jump_after_completion`); a completed drum firing again (`drum_jump/completed_drum_fires_again`)
  - a time drum's Acc through a jog completion and on a jog-hold scan (`drum_jump/acc_through_jog_completion`)
  - the return scan takes no event and no time end on any drum, and a step entered the scan before is no reason: on the rung's return, after a reset, on the entry scan, a level from scan 1, with Acc staged (`drum_settle/te_event_on_return_scan`, `te_event_after_reset`, `te_event_on_entry`, `te_level_from_scan_1`, `te_event_with_acc_staged`)
  - a completed drum's own time and event do nothing, its Acc holds, a correction keeps Acc (`drum_settle/after_jump_jog_alone`, `acc_in_completed_drum`, `event_drum_after_completion`, `correction_with_acc_staged`)
  - whether the return scan times, whether the flag itself stops a drum, what a return writes after a jog back or a jump, a return scan's jog, jump and last step, Acc by kind of time & event step (`drum_close/return_scan_ticks`, `flag_cleared_from_outside`, `flag_set_from_outside`, `return_after_jog_back`, `return_after_jump`, `return_scan_moves`, `te_acc_by_step_kind`)
  - a drum not reached keeps its rung memory, in an uncalled subroutine and in a skipped For body (`drum_idle/uncalled_subroutine`, `drum_idle/drum_in_skipped_loop`); STOP to RUN clearing it is not probed: the harness cannot switch the PLC's mode
- [x] a pin and a step's own end on one scan: the pin's move takes the scan (`drum_pins`); a drum in seconds and minutes, a 1-step drum (`drum_limits/units`, `drum_limits/single_step`)
- [x] a drum reads a DS preset on every scan its step times. A DS preset lowered under Acc mid-step ends the step. A DS of 0 or below ends the step at once (`drum_limits/preset_from_ds`, `drum_preset/entry_or_first_timing_scan`, `drum_ds/ds_preset_ends`)
- [x] search hit / miss / continuous (`search/hit_returns_address`, `search/miss_writes_minus_one`, `search/continuous_walks`)
- [x] search returns the register number of the match, -1 on miss (`search/hit_returns_address`, `search/miss_writes_minus_one`)
- [x] search continuous resumes after an old result inside the range; result=0 restarts; anything else misses (`search/continuous_walks`, `search/continuous_zero_restarts`, `search/continuous_cursor_is_address`, `search/continuous_cursor_outside_range`)
- [ ] search over a reversed range: the exporter writes it as an address list, which CLICK's Search does not take
- [x] search rung false preserves result and found (`search/false_rung_preserves`)

### Communication
- [ ] send / receive status tags
- [ ] send/receive success and error pulse for one scan
- [ ] send/receive status tags reset to defaults when rung goes false
- [ ] send/receive values applied atomically
- [ ] send sparse addresses split into multiple writes
- [ ] exception_response holds last code until next transaction

### System and faults
- [ ] fault-flag model, unmeasured choices (part `system`, expectation = pyrung's reading; `flag_probe`, a probe raises its own flag right before the instruction under test): a Block copy, Fill, Pack (bits, words, text) and Unpack (bits, words) that succeeds clears SC43 and SC44 (`flag_probe/bulk_ops_clear_flags`); a Search, Shift, event Drum, timer and counter leave SC40 (`flag_probe/boxes_leave_flags`, whose SC44 half reads off behind the false-rung read Maths); an instruction that reads its own flag as a source sees the value before it settles it (`flag_probe/source_flag_is_read_before_the_copy_settles`, `flag_probe/source_flag_in_a_math`). `flag_probe/oneshot_that_does_not_fire` reads 0 behind a false-rung read Math, and `flag_reads/oneshot_held` asks it again with a coil. Not probed: Pack text with bad text and a bad destination pointer (CLK_PTR_CONTEXT_ONLY_COPY: a pointer is for a Single Copy only)
