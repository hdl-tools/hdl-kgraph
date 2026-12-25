library ieee; use ieee.std_logic_1164.all;
package pk is
  constant four : integer := 4;
  component ge is
    generic (n : integer := four);
    port (ck, d : in std_logic; q : out std_logic_vector(3 downto 0));
  end component;
end;
