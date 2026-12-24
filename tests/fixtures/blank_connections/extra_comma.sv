// #508: A comma too many, which some tools accept: no port is left for the blank.
module cap(
`ifdef SCAN
    input logic scan_en,
`endif
    input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(clk_b, a_q, q, );
endmodule
