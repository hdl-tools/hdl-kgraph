// #284: a package task of another file, called as pkg::t().
module pt_qualified(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q, s1, s2;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    sync_pkg::sync2(a_q, s1, s2);
    q <= s2;
  end
endmodule
