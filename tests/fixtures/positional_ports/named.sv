// #487: connections by name and by .* do not depend on the order.
module cap(
`ifdef SCAN
  input logic scan_en,
`endif
  input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  logic clk;
  assign clk = clk_b;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(.clk(clk_b), .d(a_q), .q(q));
  cap u_star(.d(a_q), .q(), .*);
endmodule
