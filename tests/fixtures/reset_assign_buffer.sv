// #201: a reset buffered through a whole-net assign is one reset net. The
// child resets its flop on the buffered copy, the top on the original; both
// processes land in one group. A data copy next to it is not followed.
module rab_leaf (
    input  logic clk_i,
    input  logic rst_ni,
    input  logic d_i,
    output logic q_o
);
  always_ff @(posedge clk_i or negedge rst_ni) begin
    if (!rst_ni) q_o <= 1'b0;
    else         q_o <= d_i;
  end
endmodule

module rab_top (
    input  logic clk_i,
    input  logic rst_n,
    input  logic d_i,
    output logic q_o
);
  logic rst_buf_n, d_buf, x;
  assign rst_buf_n = rst_n;
  assign d_buf = d_i;
  always_ff @(posedge clk_i or negedge rst_n) begin
    if (!rst_n) x <= 1'b0;
    else        x <= d_buf;
  end
  rab_leaf u_leaf (.clk_i(clk_i), .rst_ni(rst_buf_n), .d_i(x), .q_o(q_o));
endmodule
