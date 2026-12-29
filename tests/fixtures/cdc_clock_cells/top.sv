// #819: library clock cells with no body, declared by [cdc] clock_cells.
module top(input clk, input en, input d, output reg q2, output reg q3, output reg q4);
  reg q1;
  always @(posedge clk) q1 <= d;
  // Declared, pins by name: gclk is the clk domain.
  wire gclk;
  ICG_CELL u_icg (.CK(clk), .E(en), .SE(1'b0), .Q(gclk));
  always @(posedge gclk) q2 <= q1;
  // Inside a generate block: the same.
  generate if (1) begin : g
    wire hclk;
    ICG_CELL u_gen (.CK(clk), .E(en), .SE(1'b0), .Q(hclk));
    always @(posedge hclk) q3 <= q1;
  end endgenerate
  // A cell the list does not declare stays its own domain.
  wire oclk;
  OTHER_CELL u_other (.CK(clk), .Q(oclk));
  always @(posedge oclk) q4 <= q1;
  sub u_sub (.c(clk), .din(q1));
endmodule
module sub(input c, input din);
  // Pins by position on a cell with no body: which pin is which is not known.
  wire k;
  ICG_CELL u_pos (c, 1'b1, 1'b0, k);
  reg r;
  always @(posedge k) r <= din;
endmodule
