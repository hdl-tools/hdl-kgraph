// #823: a qualifier holds the capture off while the source reset asserts.
module top(input clk, input rst_a_n, input rst_b_n, input d, input go,
           output reg q, output reg r, output reg s);
  reg a, en_a, en_b;
  always @(posedge clk or negedge rst_a_n) if (!rst_a_n) a <= 1'b0; else a <= d;
  // en_a is reset by rst_a_n: while it asserts, en_a is 0.
  always @(posedge clk or negedge rst_a_n) if (!rst_a_n) en_a <= 1'b0; else en_a <= go;
  // Qualified: q loads a only when en_a.
  always @(posedge clk or negedge rst_b_n) if (!rst_b_n) q <= 1'b0; else if (en_a) q <= a;
  // Qualified through logic.
  wire en_c = en_a & go;
  always @(posedge clk or negedge rst_b_n) if (!rst_b_n) r <= 1'b0; else if (en_c) r <= a;
  // Not qualified: en_b is reset by rst_b_n only.
  always @(posedge clk or negedge rst_b_n) if (!rst_b_n) en_b <= 1'b0; else en_b <= go;
  always @(posedge clk or negedge rst_b_n) if (!rst_b_n) s <= 1'b0; else if (en_b) s <= a;
endmodule
