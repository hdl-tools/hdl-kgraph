// #280: three unsynchronized clk_a -> clk_b crossings. A set_false_path with
// only -setup or -hold (or only -rise or -fall) still times the other check,
// so it waives none of them (half.sdc); with both flags it is a full false
// path (full.sdc).
module hfp_top (
    input  logic clk_a,
    input  logic clk_b,
    input  logic d,
    output logic a_o,
    output logic b_o,
    output logic c_o
);
  logic a_q, b_q, c_q;
  always_ff @(posedge clk_a) begin
    a_q <= d;
    b_q <= d;
    c_q <= d;
  end
  always_ff @(posedge clk_b) begin
    a_o <= a_q;
    b_o <= b_q;
    c_o <= c_q;
  end
endmodule
