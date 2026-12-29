// #824: the source and destination registers of each crossing.
module src_reg(input clk, input d, output reg q);
  always @(posedge clk) q <= d;
endmodule
module top(input clka, input clkb, input [5:0] din,
           output reg [3:0] q, output reg e, output reg t, output reg [3:0] u,
           output reg w, output reg wide_q);
  reg [3:0] a1, a2;
  reg [5:0] b;
  always @(posedge clka) begin a1 <= din[3:0]; a2 <= ~din[3:0]; b <= din; end
  // Two source registers through logic into one destination.
  wire [3:0] mix = a1 ^ a2;
  always @(posedge clkb) q <= mix;
  // One process, two destinations: each loads from one source.
  always @(posedge clkb) begin e <= a1[0]; t <= a2[1]; end
  // Through a blocking temporary: the destination is u, not tmp.
  reg [3:0] tmp;
  always @(posedge clkb) begin tmp = a1 & 4'h3; u <= tmp; end
  // A source register in another module, through its output port.
  wire sq;
  src_reg u_s (.clk(clka), .d(din[0]), .q(sq));
  always @(posedge clkb) w <= sq;
  // Six source registers: more than are listed.
  reg b0, b1, b2, b3, b4, b5;
  always @(posedge clka) begin b0 <= b[0]; b1 <= b[1]; b2 <= b[2]; end
  always @(posedge clka) begin b3 <= b[3]; b4 <= b[4]; b5 <= b[5]; end
  wire wide = b0 ^ b1 ^ b2 ^ b3 ^ b4 ^ b5;
  always @(posedge clkb) wide_q <= wide;
endmodule
