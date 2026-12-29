// #823: data paths between flops of one clock under different asynchronous resets.
module top(input clk, input clk2, input rst_a_n, input rst_b_n, input por_n, input d,
           output reg q, output reg qc, output reg qs, output reg qi, output reg qn,
           output reg qr, output reg q2);
  // a under rst_a_n, read by q under rst_b_n: listed.
  reg a;
  always @(posedge clk or negedge rst_a_n) if (!rst_a_n) a <= 1'b0; else a <= d;
  always @(posedge clk or negedge rst_b_n) if (!rst_b_n) q <= 1'b0; else q <= a;
  // Through combinational logic: listed, with the process on the way.
  wire an = ~a;
  always @(posedge clk or negedge rst_b_n) if (!rst_b_n) qc <= 1'b0; else qc <= an;
  // The same reset: not listed.
  always @(posedge clk or negedge rst_a_n) if (!rst_a_n) qs <= 1'b0; else qs <= a;
  // rst_i_n follows rst_a_n (an AND of it): asserting rst_a_n resets qi too.
  wire rst_i_n = rst_a_n & por_n;
  always @(posedge clk or negedge rst_i_n) if (!rst_i_n) qi <= 1'b0; else qi <= a;
  // The other way round, rst_i_n asserts alone (por_n): listed.
  reg b;
  always @(posedge clk or negedge rst_i_n) if (!rst_i_n) b <= 1'b0; else b <= d;
  always @(posedge clk or negedge rst_a_n) if (!rst_a_n) qn <= 1'b0; else qn <= b;
  // A reset synchronized from rst_a_n asserts with it: not listed.
  reg s1, rst_s_n;
  always @(posedge clk or negedge rst_a_n)
    if (!rst_a_n) begin s1 <= 1'b0; rst_s_n <= 1'b0; end else begin s1 <= 1'b1; rst_s_n <= s1; end
  always @(posedge clk or negedge rst_s_n) if (!rst_s_n) qr <= 1'b0; else qr <= a;
  // Another clock: a CDC crossing, not one of these.
  always @(posedge clk2 or negedge rst_b_n) if (!rst_b_n) q2 <= 1'b0; else q2 <= a;
endmodule
