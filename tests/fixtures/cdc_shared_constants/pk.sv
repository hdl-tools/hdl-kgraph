// #587: constants of packages that select one bit of a register.
package pk;
  parameter int K = 2;
  localparam int L = K + 1;
  typedef enum logic [2:0] {A, B = 3'd4, C} e_t;
  parameter int ZERO = 0;
endpackage
