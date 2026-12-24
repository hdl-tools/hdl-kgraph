// #497: three files define `top` and include the same header in it. The header's
// process is stored once, and its names resolve in the last file's module.
// Here and in b.sv `a_q` comes from the capture clock: no crossing.
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_b) a_q <= d;
  `include "cap.svh"
endmodule
