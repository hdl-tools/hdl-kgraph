// #509: a synchronizer module with array ports.
module sync(input logic clk, input logic d [7:0], output logic q [7:0]);
  logic s [7:0];
  always_ff @(posedge clk) begin s <= d; q <= s; end
endmodule
