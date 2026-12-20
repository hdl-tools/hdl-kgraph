// #311: clocks generated from clk_a (div_clk) and from div_clk (div4_clk).
module chain(input logic clk_a, input logic clk_b, input logic d, output logic q, output logic q2);
  logic div_clk, div4_clk, g_q, h_q, h_sync1, h_sync2;
  always_ff @(posedge clk_a) div_clk <= ~div_clk;
  always_ff @(posedge div_clk) div4_clk <= ~div4_clk;
  always_ff @(posedge div_clk) g_q <= d;
  always_ff @(posedge div4_clk) h_q <= d;
  // Unsynchronized from div_clk.
  always_ff @(posedge clk_b) q <= g_q;
  // Synchronized from div4_clk.
  always_ff @(posedge clk_b) begin
    h_sync1 <= h_q;
    h_sync2 <= h_sync1;
  end
  assign q2 = h_sync2;
endmodule
