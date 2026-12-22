// #366: sync is shared by instance array u_arr[1:0] and u_other, and gsync is
// shared by generate loop gen_blk and u_gother.
module sync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module gsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module top(
    input logic clk_a, input logic clk_b, input logic d,
    output logic [1:0] q, output logic r,
    output logic [1:0] qg, output logic rg);
  logic a_q, a_r, a_g, a_rg;
  always_ff @(posedge clk_a) begin
    a_q  <= d;
    a_r  <= ~d;
    a_g  <= d ^ a_q;
    a_rg <= ~a_g;
  end
  sync u_arr [1:0] (.clk(clk_b), .d(a_q), .q(q));
  sync u_other (.clk(clk_b), .d(a_r), .q(r));
  for (genvar i = 0; i < 2; i++) begin : gen_blk
    gsync u_sync(.clk(clk_b), .d(a_g), .q(qg[i]));
  end
  gsync u_gother (.clk(clk_b), .d(a_rg), .q(rg));
endmodule
