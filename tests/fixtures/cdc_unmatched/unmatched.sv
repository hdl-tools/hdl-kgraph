// #254: names in `[cdc] static`, `[cdc] same_clock` and SDC that match no
// net. `scan_mode` is launched in clk_b and masks clk_a logic; `clk_a` and
// `clk_b` are real clock nets, `scan_mod` and `clk_z` are not.
// test_cdc_unmatched.py builds the variants.

// A clock buffer: its output is the input's own clock (the SDC generated
// clock of unmatched_ok.sdc / unmatched_typo.sdc).
module um_buf (input logic clk_i, output logic clk_o);
  assign clk_o = clk_i;
endmodule

module um_top (input logic clk_a, input logic clk_b, input logic d, input logic [3:0] key,
               output logic [3:0] key_q, output logic buf_q);
  logic scan_mode;
  logic clk_g;
  logic [3:0] key_eff;
  always_ff @(posedge clk_b) scan_mode <= d;
  assign key_eff = key & {4{~scan_mode}};
  always_ff @(posedge clk_a) key_q <= key_eff;
  um_buf u_buf (.clk_i(clk_a), .clk_o(clk_g));
  always_ff @(posedge clk_g) buf_q <= key_q[0];
endmodule
