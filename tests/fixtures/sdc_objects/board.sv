// #269: a board wrapper next to the SoC; both it and leaf declare `clk`.
module leaf(input logic clk, d, output logic q); always_ff @(posedge clk) q <= d; endmodule
module soc(input logic clk_i, d, output logic q); leaf u(.clk(clk_i), .d(d), .q(q)); endmodule
module board(input logic clk, d, output logic q); soc u_soc(.clk_i(clk), .d(d), .q(q)); endmodule
