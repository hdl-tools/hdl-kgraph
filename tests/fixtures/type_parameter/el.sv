// #586: a type parameter has a position among the parameters.
module el #(parameter type T = logic, parameter int K = 0)
           (input logic c, input logic [7:0] d, output logic q);
  T s;
  always_ff @(posedge c) begin s <= d[K]; q <= s; end
endmodule

module el3 #(parameter type T = logic, U = logic, parameter int A = 0, int K = 0)
            (input logic c, input logic [7:0] d, output logic q);
  T s;
  always_ff @(posedge c) begin s <= d[K]; q <= s; end
endmodule
