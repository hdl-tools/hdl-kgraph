// #294: get_ports x matches tb.x (top-level), dut.x and sub.x. tb binds its
// port x to dut.x, which binds it to sub.x: both carry the top-level port.
// The crossing on x comes from board (also top-level), which feeds dut.x
// from clk_a data.
module sub(input logic clk_b, input logic x, output logic q);
  always_ff @(posedge clk_b) q <= x;
endmodule
module dut(input logic clk_b, input logic x, output logic q);
  sub u_sub(.clk_b(clk_b), .x(x), .q(q));
endmodule
module tb(input logic clk_b, input logic x, output logic q);
  dut u_dut(.clk_b(clk_b), .x(x), .q(q));
endmodule
module board(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  dut u_dut(.clk_b(clk_b), .x(a_q), .q(q));
endmodule
