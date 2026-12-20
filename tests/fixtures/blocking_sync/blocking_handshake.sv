// #261: a request synchronized through `m1 = req_q; m2 <= m1;` is one flop, so
// the data captured under m2 is not a handshake; with `<=` it is.
module hs_nb(input logic clk_a, clk_b, start, input logic [7:0] din,
             output logic [7:0] dout);
  logic req_q, m1, m2;
  logic [7:0] dat_q;
  always_ff @(posedge clk_a) begin req_q <= start; if (start) dat_q <= din; end
  always @(posedge clk_b) begin m1 <= req_q; m2 <= m1; end
  always_ff @(posedge clk_b) if (m2) dout <= dat_q;
endmodule

module hs_bn(input logic clk_a, clk_b, start, input logic [7:0] din,
             output logic [7:0] dout);
  logic req_q, m1, m2;
  logic [7:0] dat_q;
  always_ff @(posedge clk_a) begin req_q <= start; if (start) dat_q <= din; end
  always @(posedge clk_b) begin m1 = req_q; m2 <= m1; end
  always_ff @(posedge clk_b) if (m2) dout <= dat_q;
endmodule
