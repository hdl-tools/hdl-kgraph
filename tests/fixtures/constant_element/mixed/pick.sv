// Reads one bit of the register it is handed.
module pick #(parameter int K = 1) (input logic clk, input logic [7:0] p, output logic o);
  logic s;
  always_ff @(posedge clk) begin s <= p[K]; o <= s; end
endmodule
