`ifdef FAST
`define FILE_GUARD_SV
`endif
`ifndef FILE_GUARD_SV
`define FILE_GUARD_SV
module file_guard(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) q <= a_q;
endmodule
`endif
