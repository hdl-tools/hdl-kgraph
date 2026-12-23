// #487: the connection list has the conditional of the port list.
module cap(
`ifdef SCAN
  input logic scan_en,
`endif
  input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  logic scan;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(
`ifdef SCAN
    scan,
`endif
    clk_b, a_q, q);
endmodule
