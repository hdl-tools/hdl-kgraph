// #222: a quasi-static DFT control (scan mode) launched by a TCK register
// and fanned out into functional logic of the core clock. case_scan.sdc ties
// it with set_case_analysis; test_case_analysis.py builds the variants.

// The DFT controller: a TCK register (the TAP's scan-mode bit) ORed with the
// scan-mode pin, as dft_ctrl's combiner does.
module ca_dft (input logic tck, input logic trst_n, input logic d, input logic pin_scan,
               output logic scan_mode_o);
  logic tap_scan;
  always_ff @(posedge tck or negedge trst_n)
    if (!trst_n) tap_scan <= 1'b0;
    else tap_scan <= d;
  assign scan_mode_o = pin_scan | tap_scan;
endmodule

// Core logic: scan mode masks the key (through logic, two processes from the
// TCK register) and is sampled directly by one core flop.
module ca_core (input logic clk, input logic scan_mode_i, input logic [7:0] key_i,
                output logic [7:0] key_q, output logic seen_q);
  logic [7:0] key_eff;
  assign key_eff = key_i & {8{~scan_mode_i}};
  always_ff @(posedge clk) key_q <= key_eff;
  always_ff @(posedge clk) seen_q <= scan_mode_i;
endmodule

// A same-named output elsewhere: a debug block whose `scan_mode_o` is not
// the DFT controller's. A constraint on `u_dft/scan_mode_o` must not tie it.
module ca_dbg (input logic tck, input logic d, output logic scan_mode_o);
  logic dbg_q;
  always_ff @(posedge tck) dbg_q <= d;
  assign scan_mode_o = ~dbg_q;
endmodule

module ca_top (input logic tck, input logic trst_n, input logic clk, input logic d,
               input logic pin_scan, input logic [7:0] key, output logic [7:0] key_q,
               output logic seen_q, output logic dbg_q);
  logic dft_scan_mode, dbg_mode, dbg_eff;
  ca_dft u_dft (.tck(tck), .trst_n(trst_n), .d(d), .pin_scan(pin_scan),
                .scan_mode_o(dft_scan_mode));
  ca_core u_core (.clk(clk), .scan_mode_i(dft_scan_mode), .key_i(key), .key_q(key_q),
                  .seen_q(seen_q));
  ca_dbg u_dbg (.tck(tck), .d(d), .scan_mode_o(dbg_mode));
  assign dbg_eff = dbg_mode & d;
  always_ff @(posedge clk) dbg_q <= dbg_eff;
endmodule
