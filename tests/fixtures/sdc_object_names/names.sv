// #298: top drives x, xa, xb from clk_a; a sub-module reads them on clk_b.
module sub(input logic clk_b, input logic x, input logic xa, input logic xb,
           output logic [2:0] q);
  always_ff @(posedge clk_b) q <= {x, xa, xb};
endmodule
module top(input logic clk_a, input logic clk_b, input logic d,
           output logic x, output logic xa, output logic xb, output logic [2:0] q);
  always_ff @(posedge clk_a) begin
    x <= d;
    xa <= d;
    xb <= d;
  end
  sub u_sub(.clk_b(clk_b), .x(x), .xa(xa), .xb(xb), .q(q));
endmodule
