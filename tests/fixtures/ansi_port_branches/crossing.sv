module m(input logic clk_a, input logic d, output logic y,
`ifdef DBG
  input logic dbg,
`endif
  q);
  always_ff @(posedge clk_a) begin q <= d; y <= d; end
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic r);
  logic z;
  logic [1:0] v;
  m u(.clk_a(clk_a), .d(d), .y(z), .q(v[0]));
  always_ff @(posedge clk_b) r <= v[0];
endmodule
