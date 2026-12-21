module dut(input logic clk, input logic en, output logic q);
  always_ff @(posedge clk) q <= en;
endmodule
