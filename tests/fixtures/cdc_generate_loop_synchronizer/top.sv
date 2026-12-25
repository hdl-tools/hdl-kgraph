// #749: two flops per bit, written in place in a generate loop.
module top(input logic ca, cb, input logic [1:0] i, input logic [3:0] d,
           output logic [3:0] o);
  logic [3:0] w, m;
  always_ff @(posedge ca) w <= d;
  for (genvar g = 0; g < 4; g++) begin : l
    always_ff @(posedge cb) begin
      m[g] <= w[g];
      o[g] <= m[g];
    end
  end
endmodule
