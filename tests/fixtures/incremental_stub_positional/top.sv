// #836: CELL has no body. Its stub ports are made in the order the refs name
// them (CK, E, SE, Q), and u_pos binds its connections by that order.
module top(input clk, input en);
  wire gclk;
  CELL u_named (.CK(clk), .E(en), .SE(1'b0), .Q(gclk));
  sub u_sub (.c(clk));
endmodule
module sub(input c);
  wire k;
  CELL u_pos (c, 1'b1, 1'b0, k);
endmodule
