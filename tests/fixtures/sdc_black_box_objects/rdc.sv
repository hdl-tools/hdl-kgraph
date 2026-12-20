// #282: a reset launched in one domain resets a flop of another (an RDC
// crossing); the reset net is also bound to a black-box cell's input pin,
// and a false path through that pin covers the crossing.
module top(input logic clk_a, input logic clk_b, input logic req, input logic d,
           output logic q, output logic y);
  logic soft_rst_q;
  always_ff @(posedge clk_a) soft_rst_q <= req;
  bbmon u_mon(.RST(soft_rst_q), .Y(y));
  always_ff @(posedge clk_b or negedge soft_rst_q)
    if (!soft_rst_q) q <= 1'b0; else q <= d;
endmodule
